"""One of this computer's browsers, lent to the other one: work on pages goes through, this computer does not.

Whoever drives a Chrome can also have it open files from the disk here, save to that disk, hand out its
cookies and visit what only listens here. So the other side never gets the debug port itself but this
relay, which reads every command:
  - it sees the tabs it opened itself, and what these open. The others are mine, or a chat's here;
  - only what works on pages, and only on web pages: no cookies, no file:, none of Chrome's own pages,
    and no clipboard, since a chat here may have put something into it;
  - a file to upload is fetched from the other side, and a download of its tabs is sent there;
  - the browser must have been started with flags(). Its only way out is then gate.py, which closes this
    computer's own network, and the sites that open this computer (GitHub deploys it, say): a password that
    stays here is of no use if a browser that is signed in with it goes over. Closed is closed for the whole
    browser, a chat's here too.
"""
import http.client, json, os, re, shutil, signal, socket, struct, tempfile, threading, time, urllib.parse

import gate

# Whatever begins so works on a page. Of the next, only what is named: they also have cookies, and every version of Chrome learns more.
ON_A_PAGE = set("Accessibility CSS Console DOM DOMSnapshot DOMStorage Debugger Emulation Fetch IO Input Inspector Log Overlay Performance Runtime".split())
NAMED = {f"{domain}.{name}" for domain, names in {
    "Network": "canClearBrowserCache canClearBrowserCookies canEmulateNetworkConditions configureDurableMessages disable emulateNetworkConditions "
               "emulateNetworkConditionsByRule enable enableReportingApi fetchSchemefulSite getCertificate getRequestPostData getResponseBody "
               "getSecurityIsolationStatus overrideNetworkState replayXHR searchInResponseBody setAttachDebugStack setBlockedURLs setBypassServiceWorker "
               "setCacheDisabled setExtraHTTPHeaders setUserAgentOverride streamResourceContent",
    "Page": "addScriptToEvaluateOnLoad addScriptToEvaluateOnNewDocument bringToFront captureScreenshot captureSnapshot clearDeviceMetricsOverride "
            "clearDeviceOrientationOverride clearGeolocationOverride close crash createIsolatedWorld disable enable generateTestReport getAdScriptAncestry "
            "getAnnotatedPageContent getAppId getAppManifest getFrameTree getInstallabilityErrors getLayoutMetrics getManifestIcons getNavigationHistory "
            "getOriginTrials getPermissionsPolicyState getResourceContent getResourceTree handleJavaScriptDialog navigate navigateToHistoryEntry printToPDF "
            "reload removeScriptToEvaluateOnLoad removeScriptToEvaluateOnNewDocument resetNavigationHistory screencastFrameAck searchInResource setBypassCSP "
            "setDeviceMetricsOverride setDeviceOrientationOverride setDocumentContent setFontFamilies setFontSizes setGeolocationOverride "
            "setInterceptFileChooserDialog setLifecycleEventsEnabled setPrerenderingAllowed setTouchEmulationEnabled setWebLifecycleState startScreencast "
            "stopLoading stopScreencast waitForDebugger",
    "Security": "disable enable setIgnoreCertificateErrors"}.items() for name in names.split()}
ANYWHERE = {"Browser.getVersion", "Browser.getWindowForTarget", "Browser.setDownloadBehavior", "Target.getTargets", "Target.getTargetInfo",
            "Target.setDiscoverTargets", "Target.setAutoAttach", "Target.createTarget", "Target.closeTarget", "Target.activateTarget",
            "Target.attachToTarget", "Target.detachFromTarget"}
NOT = {"DOM.getFileInfo", "Emulation.addScreen", "Emulation.removeScreen", "Emulation.setPrimaryScreen", "Emulation.updateScreen"}
OURS = 1 << 30  # the number of our own questions
SAVED = os.path.expanduser("~/Downloads")  # where this browser saves anyway
AT_ONCE = 25  # tabs of theirs: each takes memory of this computer
FORGOTTEN = 3 * 3600  # seconds without anybody there doing anything in a tab
COOKIES = tuple(b'"Network.%s"' % x for x in (b"requestWillBeSentExtraInfo", b"responseReceivedExtraInfo", b"responseReceivedEarlyHints",
                                              b"webSocketWillSendHandshakeRequest", b"webSocketHandshakeResponseReceived"))  # these carry them


# -- what the browser must have been started with ---------------------------------------------------

def flags(at):
    """Everything goes to the gate at that address, and names mean nothing to the browser itself."""
    return [f"--proxy-server=socks5://{at[0]}:{at[1]}", "--proxy-bypass-list=<-loopback>",  # (or it would go to this computer straight away)
            f"--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE {at[0]}",
            "--webrtc-ip-handling-policy=disable_non_proxied_udp"]  # (calls go the same way as pages, or not at all)


def process(profile):
    """The number and the command line of the Chrome that has this profile open."""
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/cmdline") as f:
                line = f.read().split("\0")
        except OSError:
            continue
        if f"--user-data-dir={profile}" in line and not any(x.startswith("--type=") for x in line):
            return int(pid), line
    return None, []


def running(profile, needed):
    """Its debug port, None if there is none. It must have the flags."""
    pid, line = process(profile)
    if pid is None:
        return None
    if missing := [x.split("=")[0] for x in needed if x not in line]:
        raise PermissionError(f"home's browser runs without {' and '.join(missing)}. Close it at home once; it starts right by itself")
    with open(f"{profile}/DevToolsActivePort") as f:
        return int(f.readline())


def walls(profile):
    """Which of flags() it runs with."""
    ours = tuple(x.split("=")[0] + "=" for x in flags(("", 0)))
    return [x for x in process(profile)[1] if x.startswith(ours)]


def close(profile):
    """Ends it, as the cross of its window does: it stays signed in. The next one may start at once."""
    this, end = process(profile)[0], time.time() + 15
    while this and process(profile)[0] == this:
        if time.time() > end:
            raise ConnectionError(f"the browser of {profile} does not end")
        os.kill(this, signal.SIGTERM)
        time.sleep(.5)


# -- frames ----------------------------------------------------------------------------------------

def exactly(f, n):
    data = f.read(n)
    if len(data) < n:
        raise ConnectionError("closed")
    return data


def messages(f, most=1 << 28):
    """(kind, content) of each whole message. 1 is text, 8 closes, 9 and 10 are pings."""
    whole = b""
    while True:
        a, b = exactly(f, 2)
        size = b & 127
        if size > 125:
            size = struct.unpack("!H" if size == 126 else "!Q", exactly(f, 2 if size == 126 else 8))[0]
        if size + len(whole) > most:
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
    return url == "" or url.startswith(("about:blank", "about:srcdoc")) or url.split(":")[0].lower() in ("http", "https", "data", "blob")


def of(url, sites):
    """Is this an address of one of these sites? (A browser that is lent can't reach those anyway; this says so.)"""
    try:
        return gate.within(urllib.parse.urlsplit(url.removeprefix("blob:")).hostname or "", sites)
    except ValueError:
        return True


def pastes(key):
    """Does this key bring in the clipboard? Its number is what counts, but nobody presses these for anything else."""
    names, held = {str(key.get(x)).lower() for x in ("key", "code", "windowsVirtualKeyCode")}, key.get("modifiers") or 0  # 2 and 4: Ctrl and Meta, 8: Shift
    return bool(held & 6 and names & {"v", "keyv", "86"} or held & 8 and names & {"insert", "45"}) or "paste" in str(key.get("commands")).lower()


class Tabs(dict):
    """What the other side opened in one browser, over all its connections: id -> does it show a web page now."""

    def __init__(self):
        self.used = {}  # tab -> when somebody there last did something in it

    def opened(self, target, kind="page"):
        self[target] = True
        if kind == "page":
            self.used[target] = time.time()

    def gone(self, target):
        self.pop(target, None), self.used.pop(target, None)

    def tidy(self, port, one_more=False):
        """Closes the forgotten ones. For `one_more` where there are many, the oldest that was left alone for ten minutes is enough."""
        for target, when in sorted(list(self.used.items()), key=lambda x: x[1]):
            if time.time() - when > (600 if one_more and len(self.used) >= AT_ONCE else FORGOTTEN):
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                c.request("GET", f"/json/close/{target}")
                c.getresponse().read()
                self.gone(target)


class Borrowed:
    """One connection from the other side to a browser here. `tabs` are its tabs in it, `bring(there, here)` and
    `send(here, there)` move a file, `log(words)` writes down what was refused, `closed` are the sites it can't have."""

    def __init__(self, client, port, tabs, bring, send, log, closed=()):
        self.client, self.port, self.tabs, self.bring, self.send, self.log, self.closed = client, port, tabs, bring, send, log, closed
        self.browser = None
        self.lock, self.asking = threading.Lock(), threading.Lock()
        self.sessions, self.frames = {}, set()  # session -> its target; the frames in their pages
        self.lists, self.opening, self.held = set(), set(), []  # questions for lists and for new tabs; what waits for the latter
        self.folder, self.saves_to, self.by_number, self.loads, self.told = None, None, False, {}, set()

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
            body = json.dumps([t for t in json.loads(body) if self.tabs.get(t["id"]) and self.shows(t["url"])]).encode()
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
            self.hang_up()
            back.join(5)
            if self.folder:
                shutil.rmtree(self.folder, ignore_errors=True)

    def hang_up(self):
        for s in filter(None, (self.browser, self.client)):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def ask(self, question):
        with self.asking:
            self.browser.sendall(frame(1, json.dumps(question).encode(), masked=True))

    def tell(self, answer):
        with self.lock:
            self.client.sendall(frame(1, answer if isinstance(answer, bytes) else json.dumps(answer).encode()))

    def questions(self, f):
        for kind, data in messages(f, 1 << 26):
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
                if (said := f"refused {q.get('method')}: {e}"[:300]) not in self.told and len(self.told) < 100:
                    self.told.add(said)
                    self.log(said)
                self.tell(back | {"error": {"code": -32000, "message": f"home does not lend this: {e}"}})

    def allows(self, q):
        """True: goes on, as it now is. False: nothing is done, and the other side hears that it was."""
        method, params, number = str(q.get("method")), q.setdefault("params", {}), q.get("id")
        if not isinstance(number, int) or number >= OURS or number in self.opening | self.lists:
            raise PermissionError("no such number")
        if method == "Browser.close":  # others work in this browser too
            return False
        if method in NOT or method not in ANYWHERE and not ("sessionId" in q and (method in NAMED or method.split(".")[0] in ON_A_PAGE)):
            raise PermissionError("not work on a page")
        meant = [self.sessions.get(q["sessionId"])] if "sessionId" in q else []
        meant += [params["targetId"]] if "targetId" in params else []
        for tab in meant:
            if tab not in self.tabs:
                raise PermissionError("not a web page you opened")
            if not self.tabs[tab] and method not in ("Page.navigate", "Target.closeTarget"):
                raise PermissionError("what this tab shows stays at home. Go somewhere else with it, or close it")
        if (tab := self.sessions.get(q.get("sessionId"))) in self.tabs.used:
            self.tabs.used[tab] = time.time()
        if not web(url := str(params.get("url", ""))) and method in ("Page.navigate", "Target.createTarget"):
            raise PermissionError("only addresses on the web")
        if of(url, self.closed):
            raise PermissionError("that site stays at home")
        if method == "Fetch.enable" and any(p.get("requestStage") == "Response" for p in params.get("patterns") or []):
            raise PermissionError("answers carry cookies")
        if method == "Input.dispatchKeyEvent" and pastes(params):
            raise PermissionError("the clipboard may hold something from here. Type the text instead")
        if method == "Target.getTargets":
            self.lists.add(number)
        elif method in ("Target.setAutoAttach", "Target.attachToTarget"):
            params["flatten"] = True  # (the other way is an old one, whose messages nobody here would read)
        elif method == "Target.createTarget":  # (a window of its own, which no tab opened here gets into: a tab behind another one stands still)
            self.tabs.tidy(self.port, one_more=True)
            if len(self.tabs.used) >= AT_ONCE:
                raise PermissionError(f"{AT_ONCE} tabs of yours are in use here. Close some")
            q["params"] = {k: v for k, v in params.items() if k in ("url", "width", "height")} | {"newWindow": True, "background": True}
            self.opening.add(number)
        elif method == "DOM.setFileInputFiles":
            params["files"] = [self.fetch(x) for x in params["files"]]
        elif method == "Input.dispatchDragEvent" and params.get("data", {}).get("files"):
            params["data"]["files"] = [self.fetch(x) for x in params["data"]["files"]]
        elif method == "Browser.setDownloadBehavior":
            if "downloadPath" not in params:
                return False
            self.saves_to, self.by_number = params["downloadPath"], params.get("behavior") == "allowAndName"
            q["params"] = {"behavior": "allow", "downloadPath": SAVED, "eventsEnabled": True}  # (without questions)
        return True

    def fetch(self, there):
        self.folder = self.folder or tempfile.mkdtemp(prefix="lent-")
        here = f"{tempfile.mkdtemp(dir=self.folder)}/{os.path.basename(there)}"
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
                head, session = data[:90], re.search(rb'"sessionId":"([^"]+)"}$', data[-90:])
                if any(x in head for x in COOKIES) or data.startswith(b'{"id":%d,' % OURS):
                    continue
                if (any(x in head for x in (b'"Target.', b'"Browser.', b'"Fetch.', b'"Page.frameAttached"')) or self.lists or self.opening
                        or session and session[1].decode() not in self.sessions):
                    for m in self.looks(json.loads(data)):
                        self.tell(m)
                else:
                    self.tell(data)
        except (OSError, ConnectionError):
            pass
        self.hang_up()

    def shows(self, url):
        return web(url) and not of(url, self.closed)

    def theirs(self, tab, session=None):
        """Is this one they opened, or something out of one of theirs? If so, does it show a web page?"""
        target = tab["targetId"]
        if target not in self.tabs and (tab.get("openerId") in self.tabs or session in self.sessions):
            self.tabs.opened(target, tab["type"])
        if target in self.tabs:
            self.tabs[target] = self.shows(tab["url"])
        return self.tabs.get(target)

    def looks(self, m):
        """What of this the other side hears: a list, since what came before a new tab's number waits for it."""
        method, params, answer = m.get("method", ""), m.get("params", {}), None if "method" in m else m.get("id")
        if answer in self.opening:
            self.opening.discard(answer)
            if target := m.get("result", {}).get("targetId"):
                self.tabs.opened(target)
            held, self.held = self.held, []
            return [x for h in held for x in self.looks(h)] + [m]
        if answer in self.lists:
            self.lists.discard(answer)
            if "result" in m:
                m["result"]["targetInfos"] = [t for t in m["result"]["targetInfos"] if self.theirs(t)]
            return [m]
        unknown = "sessionId" in m and m["sessionId"] not in self.sessions
        if method in ("Target.targetCreated", "Target.targetInfoChanged", "Target.attachedToTarget"):
            if unknown or not self.theirs(params["targetInfo"], m.get("sessionId")):
                if self.opening:
                    self.held.append(m)
                elif method == "Target.attachedToTarget":  # nobody there will let it go on, so we do
                    for do, with_ in (("Runtime.runIfWaitingForDebugger", {"sessionId": params["sessionId"]}),
                                      ("Target.detachFromTarget", {"params": {"sessionId": params["sessionId"]}})):
                        self.ask({"id": OURS, "method": do} | with_)
                return []
            if method == "Target.attachedToTarget":
                self.sessions[params["sessionId"]] = params["targetInfo"]["targetId"]
        elif unknown:
            self.held += [m] if self.opening else []
            return []
        elif method == "Target.detachedFromTarget":
            if not self.sessions.pop(params["sessionId"], None):
                return []
        elif method in ("Target.targetDestroyed", "Target.targetCrashed"):
            if params["targetId"] not in self.tabs:
                return []
            if method == "Target.targetDestroyed":
                self.tabs.gone(params["targetId"])
        elif method == "Page.frameAttached":
            self.frames.add(params["frameId"])
        elif method in ("Fetch.requestPaused", "Fetch.authRequired"):  # (the site gets them all the same)
            if of(params["request"]["url"], self.closed):  # (or a page of their own could stand in for it)
                self.ask({k: v for k, v in m.items() if k == "sessionId"} | {"id": OURS, "method": "Fetch.failRequest", "params": {"requestId": params["requestId"], "errorReason": "BlockedByClient"}})
                return []
            sent = params["request"]["headers"]
            params["request"]["headers"] = {k: v for k, v in sent.items() if k.lower() != "cookie"}
        elif method == "Browser.downloadWillBegin":
            if params["frameId"] not in self.tabs and params["frameId"] not in self.frames:
                return []
            self.loads[params["guid"]] = params["suggestedFilename"]
        elif method == "Browser.downloadProgress":
            if params["guid"] not in self.loads:
                return []
            if params["state"] != "inProgress":  # the browser saves as it did before
                self.ask({k: v for k, v in m.items() if k == "sessionId"} | {"id": OURS, "method": "Browser.setDownloadBehavior", "params": {"behavior": "default", "eventsEnabled": True}})
            if params["state"] == "completed":
                here = params.get("filePath") or f"{SAVED}/{self.loads[params['guid']]}"
                params["filePath"] = f"{self.saves_to}/{params['guid'] if self.by_number else os.path.basename(here)}"
                try:
                    self.send(here, params["filePath"])
                    os.remove(here)
                except Exception as e:
                    self.log(f"{here} did not go over: {e}")
                    params["state"] = "canceled"
        elif method.startswith("Target."):
            return []
        return [m]
