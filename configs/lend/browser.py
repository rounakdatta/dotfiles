"""One of this computer's browsers, lent to the other one: work on pages goes through, this computer does not.

Whoever drives a Chrome can also have it open files from the disk here, save to that disk, hand out its
cookies and visit what only listens here. So the other side never gets the debug port itself but this
relay, which reads every command:
  - only what works on pages, and only on web pages: no cookies, no file:, none of Chrome's own pages;
  - a file to upload is fetched from the other side, and a download is sent there;
  - the browser must have been started with FLAGS, which close this computer's own network to its pages.
"""
import base64, http.client, json, os, re, shutil, socket, struct, tempfile, threading, time

WORK = set("Accessibility CSS Console DOM DOMSnapshot DOMStorage Debugger Emulation Fetch IO Input Inspector Log "
           "Network Overlay Page Performance Runtime Security Target".split())
ALSO = {"Browser.getVersion", "Browser.getWindowForTarget", "Browser.getWindowBounds", "Browser.setWindowBounds",
        "Browser.setContentsSize", "Browser.setDownloadBehavior"}
NOT = {"Network.getCookies", "Network.getAllCookies", "Network.setCookie", "Network.setCookies", "Network.deleteCookies",
       "Network.clearBrowserCookies", "Network.clearBrowserCache", "Network.loadNetworkResource", "DOM.getFileInfo",
       "Page.setDownloadBehavior", "Target.sendMessageToTarget", "Target.exposeDevToolsProtocol", "Target.setRemoteLocations",
       "Target.attachToBrowserTarget"}
OURS = 1 << 30  # the number of our own questions
SILENT = {"Browser.close"}  # "done", and nothing happens: others work in this browser too
COOKIES = (b'"Network.requestWillBeSentExtraInfo"', b'"Network.responseReceivedExtraInfo"')  # these carry them


# -- what the browser must have been started with ---------------------------------------------------

def flags(door=""):
    """Names and numbers of this computer lead nowhere in that browser, except the private sites' door."""
    closed = [("0.0.0.0", "255.0.0.0"), ("127.0.0.0", "255.0.0.0"), ("169.254.0.0", "255.255.0.0"), ("10.0.0.0", "255.0.0.0"),
              ("172.16.0.0", "255.240.0.0"), ("192.168.0.0", "255.255.0.0"), ("100.64.0.0", "255.192.0.0")]
    pac = ("function FindProxyForURL(url, host) { var ip = dnsResolve(host); if (!ip) return 'DIRECT';"
           f" if (ip == '{door}' && /^(https|wss):[/][/][^/:]+(:443)?([/]|$)/.test(url)) return 'DIRECT';"
           f" var closed = {json.dumps(closed)}; for (var i = 0; i < closed.length; i++)"
           " if (isInNet(ip, closed[i][0], closed[i][1])) return 'PROXY 127.0.0.1:9'; return 'DIRECT'; }")
    # (a PAC script is not asked about these: Chrome always goes to its own computer directly)
    own = ", ".join(f"MAP {x} ~NOTFOUND" for x in ("localhost", "*.localhost", "127.*", "0.*", "169.254.*", "[*"))
    return ["--host-resolver-rules=" + own,
            "--proxy-pac-url=data:application/x-ns-proxy-autoconfig;base64," + base64.b64encode(pac.encode()).decode()]


def running(profile, needed):
    """The debug port of the Chrome that has this profile open, None if none has. It must have the flags."""
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/cmdline") as f:
                line = f.read().split("\0")
        except OSError:
            continue
        if f"--user-data-dir={profile}" in line and not any(x.startswith("--type=") for x in line):
            if missing := [x.split("=")[0] for x in needed if x not in line]:
                raise PermissionError(f"home's browser runs without {' and '.join(missing)}. Close it at home once; it starts right by itself")
            with open(f"{profile}/DevToolsActivePort") as f:
                return int(f.readline())
    return None


# -- frames ----------------------------------------------------------------------------------------

def exactly(f, n):
    data = f.read(n)
    if len(data) < n:
        raise ConnectionError("closed")
    return data


def messages(f):
    """(kind, content) of each whole message. 1 is text, 8 closes, 9 and 10 are pings."""
    whole = b""
    while True:
        a, b = exactly(f, 2)
        size = b & 127
        if size > 125:
            size = struct.unpack("!H" if size == 126 else "!Q", exactly(f, 2 if size == 126 else 8))[0]
        if size > 1 << 28:
            raise ConnectionError("too large")
        key = exactly(f, 4) if b & 128 else None
        data = exactly(f, size)
        if key and size:
            pad = (key * (size // 4 + 1))[:size]
            data = (int.from_bytes(data, "big") ^ int.from_bytes(pad, "big")).to_bytes(size, "big")
        if a & 15 >= 8:
            yield a & 15, data
            continue
        whole, kind = whole + data, (a & 15) or kind
        if a & 128:
            yield kind, whole
            whole = b""


def frame(kind, data, masked=False):
    n, bit = len(data), 128 if masked else 0
    head = bytes([128 | kind, bit | n]) if n < 126 else struct.pack("!BBH", 128 | kind, bit | 126, n) if n < 65536 \
        else struct.pack("!BBQ", 128 | kind, bit | 127, n)
    return head + (b"\0\0\0\0" if masked else b"") + data  # (a key of zeros changes nothing, and is allowed)


# -- the relay -------------------------------------------------------------------------------------

def web(url):
    return url in ("", "about:blank", "about:srcdoc") or url.split(":")[0].lower() in ("http", "https", "data", "blob")


class Borrowed:
    """One connection from the other side to a browser here. `bring(there, here)` and `send(here, there)`
    move a file; `log(words)` writes down what was refused."""

    def __init__(self, client, port, bring, send, log):
        self.client, self.port, self.bring, self.send, self.log = client, port, bring, send, log
        self.lock, self.asking = threading.Lock(), threading.Lock()
        self.hidden, self.sessions = set(), {}  # targets not lent; session -> target
        self.lists, self.folder, self.saves_to = set(), None, None

    def serve(self):
        f = self.client.makefile("rb")
        first, headers = f.readline(4096).decode("latin1").split(), {}
        while line := f.readline(8192).strip():
            name, _, value = line.decode("latin1").partition(":")
            headers[name.lower()] = value.strip()
        path = first[1].rstrip("/") if len(first) == 3 and first[0] == "GET" else ""
        if headers.get("upgrade", "").lower() == "websocket" and re.fullmatch(r"/devtools/browser/[\w-]+", path):
            return self.relay(f, path, headers)
        if path not in ("/json/version", "/json/list", "/json"):
            return self.client.sendall(b"HTTP/1.1 403 Not lent\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("GET", path, headers={"Host": headers.get("host", "127.0.0.1")})
        body = c.getresponse().read()
        if path != "/json/version":
            body = json.dumps([t for t in json.loads(body) if web(t["url"])]).encode()
        self.client.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: %d\r\n\r\n" % len(body) + body)

    def relay(self, f, path, headers):
        self.browser = socket.create_connection(("127.0.0.1", self.port), 10)
        self.browser.settimeout(None)
        self.browser.sendall((f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                              f"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: {headers['sec-websocket-key']}\r\n\r\n").encode())
        g = self.browser.makefile("rb")
        while (line := g.readline()) not in (b"\r\n", b""):
            self.client.sendall(line)
        self.client.sendall(b"\r\n")
        back = threading.Thread(target=self.answers, args=(g,), daemon=True)
        back.start()
        try:
            self.questions(f)
        except (OSError, ConnectionError):
            pass
        finally:
            try:
                if self.saves_to:  # the browser saves where it did before
                    self.ask({"id": OURS, "method": "Browser.setDownloadBehavior", "params": {"behavior": "default"}})
                    time.sleep(.2)
            except OSError:  # (it is gone)
                pass
            for s in (self.browser, self.client):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            if self.folder:
                shutil.rmtree(self.folder, ignore_errors=True)

    def ask(self, question):
        with self.asking:
            self.browser.sendall(frame(1, json.dumps(question).encode(), masked=True))

    def tell(self, answer):
        with self.lock:
            self.client.sendall(frame(1, answer if isinstance(answer, bytes) else json.dumps(answer).encode()))

    def questions(self, f):
        for kind, data in messages(f):
            if kind != 1:
                if kind >= 8:
                    with self.asking:
                        self.browser.sendall(frame(kind, data, masked=True))
                continue
            q = json.loads(data)
            back = {"id": q.get("id")} | ({"sessionId": q["sessionId"]} if "sessionId" in q else {})
            try:
                if self.allows(q):
                    self.ask(q)  # written anew: what was read here is what the browser gets
                else:
                    self.tell(back | {"result": {}})
            except PermissionError as e:
                self.log(f"refused {q.get('method')}: {e}")
                self.tell(back | {"error": {"code": -32000, "message": f"home does not lend this: {e}"}})

    def allows(self, q):
        """True: goes on, as it now is. False: nothing is done, and the other side hears that it was."""
        method, params = str(q.get("method")), q.get("params") or {}
        if not isinstance(q.get("id"), int) or q["id"] >= OURS:
            raise PermissionError("no such number")
        if method in SILENT:
            return False
        if method in NOT or (method.split(".")[0] not in WORK and method not in ALSO):
            raise PermissionError("not work on a page")
        if "sessionId" in q and self.sessions.get(q["sessionId"]) in self.hidden | {None}:
            raise PermissionError("not a web page")
        if params.get("targetId") in self.hidden:
            raise PermissionError("not a web page")
        if not web(str(params.get("url", ""))) and method in ("Page.navigate", "Target.createTarget"):
            raise PermissionError("only addresses on the web")
        if method == "Fetch.enable" and any(p.get("requestStage") == "Response" for p in params.get("patterns") or []):
            raise PermissionError("answers carry cookies")
        if method == "Target.getTargets":
            self.lists.add(q.get("id"))
        if method == "DOM.setFileInputFiles":
            params["files"] = [self.fetch(x) for x in params["files"]]
        if method == "Browser.setDownloadBehavior" and "downloadPath" in params:
            self.saves_to = params["downloadPath"]
            params["downloadPath"], params["eventsEnabled"] = self.room("saved"), True
        return True

    def room(self, name):
        self.folder = self.folder or tempfile.mkdtemp(prefix="lent-")
        path = f"{self.folder}/{name}"
        os.makedirs(path, exist_ok=True)
        return path

    def fetch(self, there):
        here = f"{tempfile.mkdtemp(dir=self.room('sent'))}/{os.path.basename(there)}"
        try:
            self.bring(there, here)
        except Exception as e:
            raise PermissionError(f"{there} did not come over: {e}")
        return here

    def answers(self, g):
        try:
            for kind, data in messages(g):
                if kind != 1:
                    with self.lock:
                        self.client.sendall(frame(kind, data))
                    continue
                head = data[:90]
                if any(x in head for x in COOKIES) or data.startswith(b'{"id":%d,' % OURS):
                    continue
                if b'"Target.' in head or b'"Browser.download' in head or self.lists:
                    data = self.looks(json.loads(data))
                if data:
                    self.tell(data)
        except (OSError, ConnectionError):
            pass
        for s in (self.client, self.browser):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def looks(self, m):
        """What the browser says about its tabs: the other side sees only web pages."""
        method, params = m.get("method", ""), m.get("params", {})
        if m.get("id") in self.lists and "method" not in m:
            self.lists.discard(m["id"])
            tabs = m.get("result", {}).get("targetInfos", [])
            [self.mark(t) for t in tabs]
            if "result" in m:
                m["result"]["targetInfos"] = [t for t in tabs if t["targetId"] not in self.hidden]
        elif method in ("Target.targetCreated", "Target.targetInfoChanged", "Target.attachedToTarget"):
            tab = params["targetInfo"]
            self.mark(tab)
            if method == "Target.attachedToTarget":
                self.sessions[params["sessionId"]] = tab["targetId"]
            if tab["targetId"] in self.hidden:
                if method == "Target.attachedToTarget":  # nobody there will let it go on, so we do
                    for do, with_ in (("Runtime.runIfWaitingForDebugger", {"sessionId": params["sessionId"]}),
                                      ("Target.detachFromTarget", {"params": {"sessionId": params["sessionId"]}})):
                        self.ask({"id": OURS, "method": do} | with_)
                return None
        elif method == "Browser.downloadProgress" and params.get("state") == "completed" and self.saves_to:
            for name in os.listdir(self.room("saved")):
                if not name.endswith(".crdownload"):
                    here = f"{self.room('saved')}/{name}"
                    self.send(here, f"{self.saves_to}/{name}")
                    os.remove(here)
            if "filePath" in params:
                params["filePath"] = f"{self.saves_to}/{os.path.basename(params['filePath'])}"
        return m

    def mark(self, tab):
        """Lent as long as it shows a web page."""
        (self.hidden.discard if web(tab.get("url", "")) else self.hidden.add)(tab["targetId"])
