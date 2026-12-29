"""One of this computer's browsers, lent to the other one: work on pages goes through, this computer does not.

Whoever drives a Chrome can also have it open files from the disk here, save to that disk, hand out its
cookies and visit what only listens here. So the other side never gets the debug port itself but this
relay, which reads every command:
  - it sees the tabs it opened itself, and what these open. The others are mine, or a chat's here;
  - only what works on pages, and only on web pages: no cookies, no file:, none of Chrome's own pages,
    and no clipboard, since a chat here may have put something into it;
  - a file to upload is fetched from the other side, and a download of its tabs goes there and nowhere else;
  - the browser must have been started with flags(). Its only way out is then gate.py, which closes this
    computer's own network, and the sites that open this computer (GitHub deploys it, say): a password that
    stays here is of no use if a browser that is signed in with it goes over. Closed is closed for the whole
    browser, a chat's here too.
"""
import contextlib, http.client, itertools, json, os, re, shutil, signal, socket, struct, tempfile, threading, time, urllib.parse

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
LEAVES = {"Page.navigate", "Target.closeTarget"}  # what can be done with a tab that shows what we don't lend
COOKIES = {f"Network.{x}" for x in ("requestWillBeSentExtraInfo", "responseReceivedExtraInfo", "responseReceivedEarlyHints",
                                    "webSocketWillSendHandshakeRequest", "webSocketHandshakeResponseReceived")}  # these carry them
MOVES = {f"{domain}.{name}" for domain, names in {  # and all that such a tab says: that it goes somewhere, and is there
    "Page": "domContentEventFired frameDetached frameNavigated frameStartedLoading frameStartedNavigating frameStoppedLoading lifecycleEvent loadEventFired",
    "Runtime": "executionContextCreated executionContextDestroyed executionContextsCleared",
    "Inspector": "detached targetCrashed targetReloadedAfterCrash"}.items() for name in names.split()}
HEAD, TAIL = re.compile(rb'\{"(?:id":(\d+)|method":"([\w.]+)")[,}]'), re.compile(rb'"sessionId":"([^"]+)"\}$')  # (so Chrome writes them)
OURS = 1 << 30  # the number of our own questions
SAVED = os.path.expanduser("~/Downloads")  # where this browser saves what a click brings
THERE = "Downloads", False, None  # and where that goes on the other side: folder, by its number?, session that hears of it
AT_ONCE = 25  # tabs of theirs: each takes memory of this computer
FORGOTTEN = 3 * 3600  # seconds without anybody there doing anything in a tab
LARGE, FREE = 1 << 30, 5 << 30  # a file of theirs may have so much, and leaves so much of this computer's disk alone


# -- what the browser must have been started with ---------------------------------------------------

def flags(at):
    """Everything goes to the gate at that address, and names mean nothing to the browser itself."""
    return [f"--proxy-server=socks5://{at[0]}:{at[1]}", "--proxy-bypass-list=<-loopback>",  # (or it would go to this computer straight away)
            f"--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE {at[0]}",
            "--webrtc-ip-handling-policy=disable_non_proxied_udp"]  # (calls go the same way as pages, or not at all)


def process(profile):
    """The number and the command line of the Chrome that has this profile open. (What is about to become one, and asks, is none yet.)"""
    for pid in set(filter(str.isdigit, os.listdir("/proc"))) - {str(os.getpid())}:
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:  # (somebody's may be no text at all)
                line = os.fsdecode(f.read()).split("\0")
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
    for _ in range(50):  # (it writes that down a moment after it started)
        with contextlib.suppress(FileNotFoundError, ValueError), open(f"{profile}/DevToolsActivePort") as f:
            return int(f.readline())
        time.sleep(.1)
    raise ConnectionError("home's browser runs, but not so that anything could drive it")


def walls(profile):
    """Which of flags() it runs with."""
    ours = tuple(x.split("=")[0] + "=" for x in flags(("", 0)))
    return [x for x in process(profile)[1] if x.startswith(ours)]


def close(profile):
    """Ends it, as the cross of its window does: it stays signed in. The next one may start at once."""
    this = process(profile)[0]
    for how in (signal.SIGTERM, signal.SIGKILL):
        with contextlib.suppress(ProcessLookupError):
            os.kill(this, how) if this else None
        end = time.time() + 20
        while time.time() < end:
            if not this or process(profile)[0] != this:
                return
            time.sleep(.2)
    raise ConnectionError(f"the browser of {profile} does not end")


# -- frames ----------------------------------------------------------------------------------------

def exactly(f, n):
    data = f.read(n)
    if len(data) < n:
        raise ConnectionError("closed")
    return data


def messages(f, most=1 << 28):
    """(kind, content) of each whole message. 1 is text, 8 closes, 9 and 10 are pings."""
    parts, has = [], 0
    while True:
        a, b = exactly(f, 2)
        size = b & 127
        if size > 125:
            size = struct.unpack("!H" if size == 126 else "!Q", exactly(f, 2 if size == 126 else 8))[0]
        has += size + 64  # (a part takes room even with nothing in it)
        if has > most:
            raise ConnectionError("too large")
        key = exactly(f, 4) if b & 128 else None
        data = exactly(f, size)
        if key and size:
            pad = (key * (size // 4 + 1))[:size]
            data = (int.from_bytes(data, "big") ^ int.from_bytes(pad, "big")).to_bytes(size, "big")
        if a & 15 >= 8:
            has -= size + 64
            yield a & 15, data
            continue
        parts.append(data)
        kind = (a & 15) or kind
        if a & 128:
            yield kind, b"".join(parts)
            parts, has = [], 0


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


def press(key):
    """A key, its numbers as Chrome takes them (86.0 is 86). PermissionError: it brings in the clipboard."""
    code, held = key["windowsVirtualKeyCode"], key["modifiers"] = [int(key.get(x) or 0) for x in ("windowsVirtualKeyCode", "modifiers")]
    names = {str(key.get(x)).lower() for x in ("key", "code")}  # (the number is what counts, but nobody presses these for anything else)
    if not 0 <= code < 256 or held & 6 and (code == 86 or names & {"v", "keyv"}) or held & 8 and (code == 45 or "insert" in names) \
            or "paste" in f"{names} {key.get('commands')}".lower():  # held: 2 and 4 are Ctrl and Meta, 8 is Shift
        raise PermissionError("the clipboard may hold something from here. Type the text instead")


def click(mouse):
    if str(mouse.get("button")).lower() == "middle" or int(mouse.get("buttons") or 0) & 4:
        raise PermissionError("the middle button brings in what was last marked here")


def room():
    return shutil.disk_usage(os.path.expanduser("~")).free > FREE


def get(port, path, host="127.0.0.1"):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("GET", path, headers={"Host": host})
    return c.getresponse().read()


def remember(some, key, value=True, most=5000):
    """In a dict that forgets its oldest."""
    some[key] = value
    if len(some) > most:
        del some[next(iter(some))]


def named(name):
    """What a site calls its file, as a name that every disk takes."""
    stem, end = os.path.splitext(re.sub(r"[\0-\x1f/]", "_", os.path.basename(name)))
    return (stem.encode(errors="replace")[:180].decode(errors="ignore") or "file") + end[:20]


def free(folder, name):
    """An empty new file of that name, or of the next one that nothing has yet, as Chrome does it."""
    os.makedirs(folder, exist_ok=True)
    stem, end = os.path.splitext(name)
    for i in itertools.count():
        path = f"{folder}/{stem}{f' ({i})' if i else ''}{end}"
        with contextlib.suppress(FileExistsError):
            open(path, "x").close()
            return path


class Tabs(set):
    """What the other side opened in one browser, over all its connections. The tabs are kept in a file:
    after `lend run` starts again they are still its own, and are closed when they are forgotten."""

    def __init__(self, file=None):
        super().__init__()
        self.file, self.lock = file, threading.Lock()
        with contextlib.suppress(FileNotFoundError, ValueError), open(file or os.devnull) as f:
            self.update(json.load(f))
        self.used = dict.fromkeys(self, time.time())  # tab -> when somebody there last did something in it
        self.frames, self.files, self.asked = {}, {}, None  # the frames in them; file -> who takes it, and where to; the last who asked for one

    def keep(self):
        with self.lock, contextlib.suppress(OSError):
            if self.file:
                with open(f"{self.file}.new", "w") as f:
                    json.dump(list(self.used), f)
                os.replace(f"{self.file}.new", self.file)

    def opened(self, target, kind="page"):
        self.add(target)
        if kind == "page":
            self.used[target] = time.time()
            self.keep()

    def gone(self, target):
        self.discard(target)
        if self.used.pop(target, None):
            self.keep()

    def forget(self):
        self.clear(), self.used.clear(), self.keep()

    def tidy(self, port, one_more=False):
        """Closes the forgotten ones, and forgets those that are closed. For `one_more` where there are many, the oldest that was left alone for ten minutes is enough."""
        ours = sorted(list(self.used.items()), key=lambda x: x[1])
        open_now = {t["id"] for t in json.loads(get(port, "/json/list"))} if ours else ()
        for target, when in ours:
            if target not in open_now:
                self.gone(target)
            elif time.time() - when > (600 if one_more and len(self.used) >= AT_ONCE else FORGOTTEN):
                get(port, f"/json/close/{target}")
                self.gone(target)

    def takes(self, file, who):
        """Where to with this file, if it is `who` that takes it: every connection hears of every file. The one that asked for it does, or else the first."""
        with self.lock:
            if file not in self.files:
                by, where, when = self.asked or (None, None, 0)
                remember(self.files, file, (by, where) if time.time() - when < 60 else (who, THERE))
                self.asked = None
            by, where = self.files[file]
            return where if by is who else None


class Borrowed:
    """One connection from the other side to a browser here. `tabs` are its tabs in it, `bring(there, here)` and
    `send(here, there, free)` move a file, `log(words)` writes down what was refused, `closed` are the sites it can't have."""

    def __init__(self, client, port, tabs, bring, send, log, closed=()):
        self.client, self.port, self.tabs, self.bring, self.send, self.log, self.closed = client, port, tabs, bring, send, log, closed
        self.browser, self.told = None, set()
        self.lock, self.asking, self.ready = threading.Lock(), threading.Lock(), threading.Event()
        self.sessions, self.shown, self.mine = {}, {}, set()  # session -> its target; target, of anybody -> do we lend what it shows; those that are theirs
        self.waiting, self.opening, self.held = {}, set(), []  # the questions that went on; of these, those for new tabs; what waits for their answer
        self.watches, self.paused = False, {}  # does the other side want to hear of its tabs; the requests that wait for its word
        self.loads, self.pages, self.carrying = {}, {}, []  # file -> its name, and where to if it goes over; file -> the sessions that hear of it
        self.brought = self.saves_to = None  # folders here: what was fetched to upload; what Chrome saves when a file was asked for

    def serve(self):
        self.client.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, struct.pack("ll", 60, 0))  # (who doesn't listen any more is gone)
        f = self.client.makefile("rb")
        first, headers = f.readline(4096).decode("latin1").split(), {}
        for line in itertools.takewhile(bytes.strip, (f.readline(8192) for _ in range(100))):
            name, _, value = line.decode("latin1").partition(":")
            headers[name.lower()] = value.strip()
        path = first[1].rstrip("/") if len(first) == 3 and first[0] == "GET" else ""
        if headers.get("upgrade", "").lower() == "websocket" and re.fullmatch(r"/devtools/browser/[\w-]+", path):
            return self.relay(f, path, headers)
        if path not in ("/json/version", "/json/list", "/json"):
            return self.client.sendall(b"HTTP/1.1 403 Not lent\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        body = get(self.port, path, headers.get("host", "127.0.0.1"))
        if path != "/json/version":
            body = json.dumps([t for t in json.loads(body) if t["id"] in self.tabs and self.shows(t["url"])]).encode()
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
            self.saves()  # We hear of every file and every tab ourselves, whatever the other side wants to hear.
            self.ask({"id": OURS + 1, "method": "Target.setDiscoverTargets", "params": {"discover": True}})
            if self.ready.wait(20):
                self.questions(f)
        except (OSError, ValueError) as e:  # (ValueError: no message at all)
            self.log(e) if isinstance(e, ValueError) else None
        finally:
            self.hang_up()
            for thread in (back, *self.carrying):
                thread.join()
            if (self.tabs.asked or [None])[0] is self:
                self.tabs.asked = None
            for folder in filter(None, (self.brought, self.saves_to)):
                shutil.rmtree(folder, ignore_errors=True)

    def hang_up(self):
        for s in filter(None, (self.browser, self.client)):
            with contextlib.suppress(OSError):
                s.shutdown(socket.SHUT_RDWR)

    def ask(self, question):
        with self.asking:
            self.browser.sendall(frame(1, json.dumps(question).encode(), masked=True))

    def tell(self, answer):
        with self.lock:
            self.client.sendall(frame(1, answer if isinstance(answer, bytes) else json.dumps(answer).encode()))

    def once(self, said):
        if said not in self.told and len(self.told) < 100:
            self.told.add(said)
            self.log(said)

    def saves(self, folder=None):
        """Where Chrome puts the next files: under a number in that folder without asking anybody, or as always. It says so either way."""
        how = {"behavior": "allowAndName", "downloadPath": folder} if folder else {"behavior": "default"}
        self.ask({"id": OURS, "method": "Browser.setDownloadBehavior", "params": how | {"eventsEnabled": True}})

    def questions(self, f):
        for kind, data in messages(f, 1 << 24):
            if kind != 1:
                if kind >= 8:
                    with self.asking:
                        self.browser.sendall(frame(kind, data, masked=True))
                continue
            q = json.loads(data)
            back = {"id": q.get("id")} | ({"sessionId": q["sessionId"]} if "sessionId" in q else {})
            try:
                if not self.allows(q):
                    self.tell(back | {"result": {}})
                    continue
            except PermissionError as e:
                self.once(f"refused {q.get('method')}: {e}"[:300])
                self.tell(back | {"error": {"code": -32000, "message": f"home does not lend this: {e}"}})
                continue
            except (LookupError, TypeError, ValueError, AttributeError, ArithmeticError) as e:  # others may work over this connection too
                self.tell(back | {"error": {"code": -32602, "message": f"home did not understand this: {type(e).__name__}"}})
                continue
            self.waiting[q["id"]] = q["method"], q.get("sessionId"), q["params"].get("requestId")
            self.ask(q)  # written anew: what was read here is what the browser gets

    def allows(self, q):
        """True: goes on, as it now is. False: nothing is done, and the other side hears that it was."""
        method, number, session = str(q.get("method")), q.get("id"), q.get("sessionId")
        params = q["params"] = q.get("params") or {}
        if type(number) is not int or not 0 <= number < OURS or number in self.waiting:
            raise PermissionError("no such number")
        if method == "Browser.close":  # others work in this browser too
            return False
        if method in NOT or method not in ANYWHERE and not (session and (method in NAMED or method.split(".")[0] in ON_A_PAGE)):
            raise PermissionError("not work on a page")
        meant = [self.sessions.get(session)] if "sessionId" in q else []
        meant += [params["targetId"]] if "targetId" in params else []
        for tab in meant:
            if tab not in self.tabs:
                raise PermissionError("not a web page you opened")
            if not self.shown.get(tab) and method not in LEAVES:
                raise PermissionError("what this tab shows stays at home. Go somewhere else with it, or close it")
        if (tab := self.sessions.get(session)) in self.tabs.used:
            self.tabs.used[tab] = time.time()
        if not web(url := str(params.get("url", ""))) and method in ("Page.navigate", "Target.createTarget"):
            raise PermissionError("only addresses on the web")
        if of(url, self.closed):
            raise PermissionError("that site stays at home")
        if params.get("interceptResponse") or method == "Fetch.enable" and any(p.get("requestStage") == "Response" for p in params.get("patterns") or []):
            raise PermissionError("answers carry cookies")
        if method.startswith("Fetch.") and "requestId" in params and not self.paused.pop((session, params["requestId"]), None):
            raise PermissionError("no request that you were told of waits under this number")
        if method == "Input.dispatchKeyEvent":
            press(params)
        elif method in ("Input.dispatchMouseEvent", "Input.emulateTouchFromMouseEvent"):
            click(params)
        elif method == "Target.setDiscoverTargets":
            if session:
                raise PermissionError("the browser says that, not a tab")
            self.watches = bool(params.get("discover"))
            if not self.watches:
                return False
            self.ask({"id": OURS, "method": method, "params": {"discover": False}})  # (switched on again, it says anew what there is)
            q["params"] = {"discover": True}
        elif method in ("Target.setAutoAttach", "Target.attachToTarget"):
            params["flatten"] = True  # (the other way is an old one, whose messages nobody here would read)
            if method == "Target.setAutoAttach" and not session:
                params["waitForDebuggerOnStart"] = False  # (or the tabs that others open would wait too)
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
        elif method == "Browser.setDownloadBehavior":  # one file goes where they say. A later one that nobody asked for goes to THERE again
            if folder := params.get("downloadPath"):
                self.saves_to = self.saves_to or tempfile.mkdtemp(prefix="lent-")
                self.tabs.asked = self, (str(folder), params.get("behavior") == "allowAndName", session), time.time()
                self.saves(self.saves_to)
            return False
        return True

    def fetch(self, there):
        if not room():
            raise PermissionError("home's disk is nearly full")
        self.brought = self.brought or tempfile.mkdtemp(prefix="lent-")
        for old in os.scandir(self.brought):  # (a page may read its file long after it got it, but not for ever)
            if time.time() - old.stat().st_mtime > FORGOTTEN:
                shutil.rmtree(old, ignore_errors=True)
        here = f"{tempfile.mkdtemp(dir=self.brought)}/{os.path.basename(there)}"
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
                try:
                    heard = self.looks(data)
                except (LookupError, TypeError, ValueError, AttributeError) as e:  # what can't be read here does not go over
                    self.once(f"not understood: {type(e).__name__} {e} in {data[:80]!r}")
                    continue
                for m in heard:
                    self.tell(m)
        except OSError:
            pass
        finally:
            self.hang_up()

    def shows(self, url):
        return web(url) and not of(url, self.closed)

    def theirs(self, tab, session=None):
        """Is this one they opened, or something out of one of theirs? And do we lend what it shows now?"""
        target = tab["targetId"]
        self.shown[target] = self.shows(tab["url"])
        if target not in self.tabs and (tab.get("openerId") in self.tabs or session in self.sessions):
            self.tabs.opened(target, tab["type"])
        if target in self.tabs:
            self.mine.add(target)
        return target in self.mine and self.shown[target]

    def looks(self, data):
        """What of this the other side hears: a list, since what came before a new tab's number waits for it."""
        head, tail = HEAD.match(data), TAIL.search(data[-90:])
        session = tail and tail[1].decode()
        if head and head[1]:
            return self.answered(int(head[1]), session, data)
        method = head[2].decode() if head else ""
        domain, tab = method.split(".")[0], self.sessions.get(session)
        if domain in ("Target", "Browser"):
            return self.happened(method, session, data)
        if tab is None:
            self.held += [data] if self.opening else []
        elif domain == "Fetch" or method in ("Page.frameAttached", "Page.frameDetached", "Page.downloadWillBegin", "Page.downloadProgress"):
            return self.happened(method, session, data)
        elif method in MOVES or self.shown.get(tab) and method not in COOKIES:
            return [data]
        return []

    def answered(self, number, session, data):
        if number >= OURS:
            if number == OURS + 1:
                self.ready.set()
            elif number == OURS + 2:
                [remember(self.tabs.frames, x.decode()) for x in re.findall(rb'"frame":\{"id":"(\w+)"', data)]
            return []
        method, _, request = self.waiting.pop(number, (None, None, None))
        if method is None:
            return []
        wrong, nothing = (re.match(rb'\{"id":\d+,"%s' % x, data) for x in (b'error":', rb'result":\{\}'))
        if method == "Target.createTarget":
            self.opening.discard(number)
            if not wrong:
                target = json.loads(data)["result"]["targetId"]
                self.tabs.opened(target), self.mine.add(target), self.shown.setdefault(target, True)
            held, self.held = self.held, []
            return [x for h in held for x in self.looks(h)] + [data]
        if wrong and request:  # (it waits on)
            remember(self.paused, (session, request))
        if wrong or nothing:
            return [data]
        if method == "Target.getTargets":
            m = json.loads(data)
            m["result"]["targetInfos"] = [t for t in m["result"]["targetInfos"] if self.theirs(t)]
            return [m]
        if session and not self.shown.get(self.sessions.get(session)) and method not in LEAVES:  # it was asked before the tab went there
            return [{"id": number, "sessionId": session, "error": {"code": -32000, "message": "home does not lend this: what this tab shows stays at home"}}]
        return [data]

    def happened(self, method, session, data):
        """The same, for what has to be read as a whole."""
        m = json.loads(data)
        params, unknown = m["params"], session and session not in self.sessions
        if method in ("Target.targetCreated", "Target.targetInfoChanged", "Target.attachedToTarget"):
            attached = method == "Target.attachedToTarget"
            if unknown or not self.theirs(params["targetInfo"], session if attached else None):
                if self.opening:
                    self.held.append(data)
                elif attached:  # nobody there will let it go on, so we do
                    for do, with_ in (("Runtime.runIfWaitingForDebugger", {"sessionId": params["sessionId"]}),
                                      ("Target.detachFromTarget", {"params": {"sessionId": params["sessionId"]}} | ({"sessionId": session} if session else {}))):
                        self.ask({"id": OURS, "method": do} | with_)
                return []
            if attached:
                self.sessions[params["sessionId"]] = params["targetInfo"]["targetId"]
                if params["targetInfo"]["type"] in ("page", "iframe"):  # (later frames announce themselves)
                    self.ask({"id": OURS + 2, "sessionId": params["sessionId"], "method": "Page.getFrameTree"})
            return [m] if attached or self.watches else []
        if method == "Target.detachedFromTarget":
            return [m] if self.sessions.pop(params["sessionId"], None) else []
        if method in ("Target.targetDestroyed", "Target.targetCrashed"):
            target = params["targetId"]
            if target not in self.mine:
                self.held += [data] if self.opening else []
                return []
            if method == "Target.targetDestroyed":
                self.mine.discard(target), self.shown.pop(target, None), self.tabs.gone(target)
            return [m] if self.watches else []
        if method.startswith("Target.") or unknown:
            return []
        if method.startswith("Fetch."):  # (the site gets its cookies all the same)
            if of(params["request"]["url"], self.closed):  # (or a page of their own could stand in for it)
                self.ask({"id": OURS, "sessionId": session, "method": "Fetch.failRequest", "params": {"requestId": params["requestId"], "errorReason": "BlockedByClient"}})
                return []
            params["request"]["headers"] = {k: v for k, v in params["request"]["headers"].items() if k.lower() != "cookie"}
            remember(self.paused, (session, params["requestId"]))
            return [m]
        if method in ("Page.frameAttached", "Page.frameDetached"):
            if method == "Page.frameAttached":
                remember(self.tabs.frames, params["frameId"])
            elif params.get("reason") != "swap":
                self.tabs.frames.pop(params["frameId"], None)
            return [m] if method in MOVES or self.shown.get(self.sessions[session]) else []
        return self.saved(method, session, m)

    def saved(self, method, session, m):
        """A file comes. Chrome says so to every connection, and to the session of its page as well."""
        file, params = m["params"]["guid"], m["params"]
        name, where = self.loads.get(file, (None, None))
        over, here = params.get("state", "inProgress") != "inProgress", params.get("filePath")
        if method == "Page.downloadWillBegin":
            self.pages.setdefault(file, []).append(session)
        elif method == "Page.downloadProgress":
            return [] if over and where else [m]  # (it is over once it is there)
        elif method == "Browser.downloadWillBegin":
            frame_ = params["frameId"]
            where = self.tabs.takes(file, self) if frame_ in self.tabs or frame_ in self.tabs.frames else None
            remember(self.loads, file, (named(params["suggestedFilename"]), where))
        elif method != "Browser.downloadProgress" or not name:
            return []
        elif over and where:
            self.saves() if where is not THERE else None  # as before
            self.carrying = [t for t in self.carrying if t.is_alive()] + [threading.Thread(target=self.carry, args=(m, name, where, here), daemon=True)]
            self.carrying[-1].start()
            return []
        elif over:
            if here and os.path.dirname(here) == self.saves_to:  # a chat here saved this one meanwhile, and it is under a number now
                threading.Thread(target=shutil.move, args=(here, free(SAVED, name)), daemon=True).start()
            self.pages.pop(file, None)
        elif where and (max(params["totalBytes"], params["receivedBytes"]) > LARGE or not room()):
            self.once(f"no room for {name}")
            self.ask({"id": OURS, "method": "Browser.cancelDownload", "params": {"guid": file}})
        if method.startswith("Page."):
            return [m]
        return [m | ({"sessionId": where[2]} if where[2] else {})] if where and where is not THERE else []

    def carry(self, m, name, where, here):
        """A file of theirs is here: it goes over, and is not here any more. Only then do they hear of it."""
        params, (folder, by_number, session) = m["params"], where
        if params["state"] == "completed":
            try:
                if os.path.getsize(here) > LARGE:
                    raise ValueError("too large")
                params["filePath"] = self.send(here, f"{folder}/{params['guid'] if by_number else name}", where is THERE)
                self.log(f"{name} went to {params['filePath']} there")
            except Exception as e:
                self.log(f"{name} did not go over: {e}")
                params["state"] = "canceled"
            finally:
                with contextlib.suppress(OSError, TypeError):
                    os.remove(here)
        with contextlib.suppress(OSError):
            if where is not THERE:
                self.tell(m | ({"sessionId": session} if session else {}))
            for page in self.pages.pop(params["guid"], []):
                self.tell({"method": "Page.downloadProgress", "params": {k: v for k, v in params.items() if k != "filePath"}, "sessionId": page})
