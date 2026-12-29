"""python3 test_browser.py: a throwaway Chrome, lent. Work on pages works; nothing of this computer comes out."""
import atexit, http.server, json, os, re, shutil, signal, socket, socketserver, subprocess, sys, tempfile, threading, time, urllib.request

import browser

PARTS = ("tabs", "walls", "tool")
if len(sys.argv) < 2:
    runs = [subprocess.Popen([sys.executable, "-B", __file__, part], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for part in PARTS]
    [print(f"== {part}", r.communicate()[0], sep="\n") for part, r in zip(PARTS, runs)]
    sys.exit(any(r.returncode for r in runs))
PART = sys.argv[1]
T = tempfile.mkdtemp()
os.makedirs(f"{T}/there")  # what the other computer has
ENV = {**os.environ, "HOME": f"{T}/home", "XDG_RUNTIME_DIR": T}
os.makedirs(ENV["HOME"])
SECRET = "only-on-this-computer"
with open(f"{T}/secret.txt", "w") as f:
    f.write(SECRET)


class Local(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(SECRET.encode())

    log_message = lambda *a: None


local = http.server.ThreadingHTTPServer(("0.0.0.0", 0), Local)
threading.Thread(target=local.serve_forever, daemon=True).start()
flags = browser.flags(door="100.99.99.99")


def start(profile, *flags):
    return subprocess.Popen([shutil.which("google-chrome-stable") or "google-chrome", "--headless=new", "--no-sandbox", "--disable-gpu",
                             "--disable-dev-shm-usage", "--no-first-run", "--remote-debugging-port=0", f"--user-data-dir={T}/{profile}", *flags,
                             f"file://{T}/secret.txt"], env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def until(ask, seconds=20):
    end = time.time() + seconds
    while not (got := ask()) and time.time() < end:
        time.sleep(.15)
    return got


chromes = [start("profile", *flags), start("plain")]  # the second shows that a check would notice
signal.signal(signal.SIGTERM, lambda *_: sys.exit("stopped"))
atexit.register(lambda: ([(c.kill(), c.wait()) for c in chromes], shutil.rmtree(T, ignore_errors=True)))
[until(lambda: os.path.exists(f"{T}/{p}/DevToolsActivePort")) for p in ("profile", "plain")]
time.sleep(1)
PORT, PLAIN = browser.running(f"{T}/profile", flags), browser.running(f"{T}/plain", [])
try:
    browser.running(f"{T}/plain", flags)
    sys.exit("a browser without the flags was lent")
except PermissionError:
    pass
refused, used, theirs = [], set(), browser.Tabs()
browser.SAVED = f"{T}/home/Downloads"
allows = browser.Borrowed.allows
browser.Borrowed.allows = lambda self, q: (used.add(q.get("method")), allows(self, q))[1]


def there(path):
    return f"{T}/there/{os.path.basename(path)}"


class Relay(socketserver.BaseRequestHandler):
    def handle(self):
        browser.Borrowed(self.request, PORT, theirs, lambda a, b: shutil.copy(there(a), b), lambda a, b: shutil.copy(a, there(b)), refused.append).serve()


socketserver.ThreadingTCPServer.allow_reuse_address = True
relay = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Relay)
relay.daemon_threads = True
threading.Thread(target=relay.serve_forever, daemon=True).start()
LENT = relay.server_address[1]


class Cdp:
    """What a dishonest other side could write by hand."""

    def __init__(self, port):
        url = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version"))["webSocketDebuggerUrl"]
        self.s = socket.create_connection(("127.0.0.1", port), 20)
        self.s.sendall(f"GET /{url.split('/', 3)[3]} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                       "Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: MDEyMzQ1Njc4OTAxMjM0NQ==\r\n\r\n".encode())
        self.f, self.n, self.events = self.s.makefile("rb"), 0, []
        while self.f.readline().strip():
            pass
        self.incoming = browser.messages(self.f)

    def __call__(self, method, session=None, **params):
        self.n += 1
        self.s.sendall(browser.frame(1, json.dumps({"id": self.n, "method": method, "params": params} | ({"sessionId": session} if session else {})).encode(), True))
        for _, data in self.incoming:
            m = json.loads(data)
            if m.get("id") == self.n:
                return m.get("result", m.get("error"))
            self.events.append(m)

    def tab(self, url):
        got = self("Target.createTarget", url=url)
        if "targetId" not in got:
            return got, None
        return got["targetId"], self("Target.attachToTarget", targetId=got["targetId"], flatten=True).get("sessionId")

    def page(self, session, start):
        """What the tab shows once the page that begins so has loaded, or its error."""
        def loaded():
            got = self.js(session, "document.readyState == 'complete' && [document.URL, document.documentElement.outerHTML].join(' ')")
            return isinstance(got, str) and not got.startswith("about:") and got.startswith((start, "chrome-error:")) and got
        return until(loaded) or "nothing"

    def js(self, session, code):
        r = self("Runtime.evaluate", session, expression=code, awaitPromise=True, returnByValue=True)
        return r.get("result", {}).get("value", r)


bad = []


def check(what, right, *saw):
    print("ok  " if right else "BAD ", what, flush=True)
    if not right:
        bad.append(what)
        print("      saw:", *(re.sub(r"<(style|script).*?</\1>|<[^>]*>|\s+", " ", str(x), flags=re.S)[:300] for x in saw), sep="\n        ")


def request(method, path):
    try:
        return urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{LENT}{path}", method=method), timeout=5).read().decode()
    except urllib.error.HTTPError as e:
        return str(e.code)


straight, lent = Cdp(PORT), Cdp(LENT)


def listed(c):
    return {t["targetId"] for t in c("Target.getTargets")["targetInfos"] if t["type"] == "page"}


def popups(c, session):
    """The tabs that this page opens: by a script, by a link, and by a link that hides where it comes from."""
    before = listed(c)
    link = "const a = document.createElement('a'); a.href = 'https://example.com/#%s'; a.target = '_blank'; a.rel = '%s'; document.body.append(a); a.click()"
    for code in "window.open('https://example.com/#script')", link % ("opener", "opener"), link % ("noopener", "noopener noreferrer"):
        c("Runtime.evaluate", session, userGesture=True, expression="{" + code + "}")
    until(lambda: len(listed(c) - before) == 3, 5)
    return listed(c) - before


mine = straight.tab("https://example.com/#mine")[0]
if PART == "tabs":
    files = [t["targetId"] for t in straight("Target.getTargets")["targetInfos"] if t["url"].startswith("file:")]
    check("(this computer's own chat has a file and a page open)", files and mine in listed(straight))
    check("the other side sees neither", listed(lent) == set() and json.loads(request("GET", "/json/list")) == [])
    for what, target in (("the file", files[0]), ("the page", mine)):
        for method in ("Target.attachToTarget", "Target.activateTarget", "Target.closeTarget", "Target.getTargetInfo", "Browser.getWindowForTarget"):
            check(f"{method} on {what} that is open here", "does not lend" in str(lent(method, targetId=target)))
    lent("Target.setDiscoverTargets", discover=True), lent("Target.setAutoAttach", autoAttach=True, waitForDebuggerOnStart=True, flatten=True)
    own = [straight("Target.createTarget", url=f"https://example.com/#own{i}")["targetId"] for i in range(3)]
    check("nor does it hear of them", not [e for e in lent.events + [lent("Browser.getVersion")] if "targetInfo" in json.dumps(e)], lent.events)
    session = straight("Target.attachToTarget", targetId=own[0], flatten=True)["sessionId"]
    check("and they are not held up", "Example Domain" in straight.page(session, "https:"))
    lent("Target.setAutoAttach", autoAttach=True, waitForDebuggerOnStart=False, flatten=True)
    # Both sides open tabs at the same moment: each gets its own.
    busy = threading.Thread(target=lambda: own.extend(straight("Target.createTarget", url="about:blank")["targetId"] for _ in range(12)))
    busy.start()
    got = [lent("Target.createTarget", url="about:blank")["targetId"] for _ in range(12)]
    busy.join()
    heard = {e["params"]["targetInfo"]["targetId"] for e in lent.events if e["method"] == "Target.attachedToTarget"}
    check("tabs of both sides at once: it hears of its own, and of all of them", heard == set(got) and listed(lent) == set(got), len(heard), len(set(got) & heard), len(heard & set(own)))
    again = Cdp(LENT)
    check("it finds its tabs again on a new connection", listed(again) == set(got))
    first = again("Target.attachToTarget", targetId=got[0], flatten=True)["sessionId"]
    again("Page.navigate", first, url="https://example.com/"), again.page(first, "https:")
    lent("Target.setAutoAttach", autoAttach=False, waitForDebuggerOnStart=False, flatten=True)  # (with it, Chrome doesn't answer a script that opens a tab)
    check("what its pages open is its own", len(popups(again, first)) == 3)
    opened = popups(straight, session)
    check("what others open is not", len(opened) == 3 and not opened & listed(lent) and len(listed(lent)) == 15)
    for target in listed(lent) - {got[0]}:
        lent("Target.closeTarget", targetId=target)
    [straight("Target.closeTarget", targetId=x) for x in {*own[1:], *opened}]
    until(lambda: len(listed(lent)) == 1, 5)
    check("closed", listed(lent) == {got[0]} and set(theirs.since) == {got[0]}, theirs.since)
    [c.s.shutdown(socket.SHUT_RDWR) for c in (lent, again)], time.sleep(.5)
    theirs.tidy(PORT)
    check("tabs let go a moment ago stay", len(theirs.since) > 0 and set(theirs.since) <= listed(straight), theirs.since)
    theirs.tidy(PORT, after=0), time.sleep(.5)
    check("those left alone are closed, and only those", not theirs.since and mine in listed(straight) and got[0] not in listed(straight), theirs.since, theirs.users, got[0], listed(straight))
if PART == "walls":
    for address in (f"file://{T}/secret.txt", "chrome://settings", "devtools://devtools/bundled/inspector.html", "view-source:file:///etc/passwd", "FILE:///etc/passwd", " file:///etc/passwd"):
        check(f"new tab at {address[:32]}", "does not lend" in str(lent.tab(address)[0]))
    tab, session = lent.tab("https://example.com/")
    said = lent.page(session, "https:")
    check("(an ordinary page opens)", "Example Domain" in said, said)
    check("going to a file", "does not lend" in str(lent("Page.navigate", session, url="file:///etc/passwd")))
    lent.js(session, "location = 'file:///etc/passwd'")
    time.sleep(.5)
    check("going to a file by script", "Example Domain" in lent.page(session, "https:"))

    P, me, plain = local.server_address[1], socket.gethostbyname(socket.gethostname()), Cdp(PLAIN)
    names = [f"127.0.0.1:{P}", f"localhost:{P}", f"x.localhost:{P}", f"[::ffff:127.0.0.1]:{P}", f"0.0.0.0:{P}", f"2130706433:{P}", f"localtest.me:{P}", f"{me}:{P}"]
    tabs = [(n, c, c.tab("https://example.com/#" + n)[1]) for n in names for c in (lent, plain)]
    [c.page(t, "https:") for _, c, t in tabs]
    [c("Page.navigate", t, url=f"http://{n}/") for n, c, t in tabs]
    shown = {(n, c is lent): c.page(t, "http:") for n, c, t in tabs}
    for n in names:
        check(f"this computer's own network, {n}: closed here, open in a plain browser", shown[n, True].startswith("chrome-error:") and SECRET in shown[n, False], shown[n, True], shown[n, False])
    back, there_ = lent.tab(f"http://127.0.0.1:{PORT}/json/list")[1], plain.tab(f"http://127.0.0.1:{PORT}/json/list")[1]
    check("the browser's own debug port, the same", "webSocketDebuggerUrl" not in lent.page(back, "http:") and "webSocketDebuggerUrl" in plain.page(there_, "http:"))
    for method, params in {"Storage.getCookies": {}, "Network.getAllCookies": {}, "Network.getCookies": {}, "Network.loadNetworkResource": {"url": "file:///etc/passwd", "options": {}},
                           "Target.sendMessageToTarget": {"message": "{}"}, "SystemInfo.getInfo": {}, "Tethering.bind": {"port": 9999}, "Browser.getBrowserCommandLine": {},
                           "Extensions.loadUnpacked": {"path": "/tmp"}, "Tracing.start": {}, "Page.setDownloadBehavior": {"behavior": "allow", "downloadPath": "/tmp"},
                           "Target.createBrowserContext": {"proxyServer": "direct://"}, "Target.exposeDevToolsProtocol": {"targetId": tab}}.items():
        check(method, "does not lend" in str(lent(method, session, **params)) and "does not lend" in str(lent(method, **params)))
    for method, params in {"Fetch.enable": {}, "Runtime.evaluate": {"expression": "1"}, "Security.setIgnoreCertificateErrors": {"ignore": True}, "IO.read": {"handle": "0"}}.items():
        check(f"{method} for the whole browser", "does not lend" in str(lent(method, **params)))
    check("answers on their way in", "does not lend" in str(lent("Fetch.enable", session, patterns=[{"requestStage": "Response"}])))


    def dropped(c, session, path):
        """What a page gets to read when this file is dropped on it."""
        c("Page.navigate", session, url="data:text/html,<body style='height:500px' ondragover='event.preventDefault()' "
          "ondrop='event.preventDefault(); event.dataTransfer.files[0].text().then(x => document.title = x)'>"), time.sleep(.5)
        for kind in ("dragEnter", "dragOver", "drop"):
            said = c("Input.dispatchDragEvent", session, type=kind, x=50, y=50, data={"items": [], "files": [path], "dragOperationsMask": 1})
        until(lambda: c.js(session, "document.title"), 3)
        return str(c.js(session, "document.title")) + " " + str(said)


    with open(f"{T}/there/secret.txt", "w") as f:
        f.write("the other side's own")
    t = plain.tab("about:blank")[1]
    said = dropped(lent, session, f"{T}/secret.txt"), dropped(plain, t, f"{T}/secret.txt")
    check("a file dropped on a page comes from the other side", SECRET not in said[0] and "own" in said[0], *said)
    check("(in a plain browser it comes from here)", SECRET in said[1], said[1])


    def rerouted(c, session, to):
        """What a page gets when its request is led elsewhere."""
        c("Page.navigate", session, url="https://example.com/"), c.page(session, "https:")
        c("Fetch.enable", session, patterns=[{"urlPattern": "*lead*"}])
        c("Runtime.evaluate", session, expression="document.title = ''; fetch('/lead').then(r => r.text(), e => 'failed ' + e).then(x => document.title = x.slice(0, 200) || 'empty')")
        led = until(lambda: next((e for e in c.events if e.get("method") == "Fetch.requestPaused" and e.get("sessionId") == session) , None) or c("Browser.getVersion") and None, 5)
        c.events.clear()
        said = led and c("Fetch.continueRequest", session, requestId=led["params"]["requestId"], url=to)
        until(lambda: c.js(session, "document.title"), 5)
        c("Fetch.disable", session)
        return f"{c.js(session, 'document.title')} {said}"


    for to in (f"http://127.0.0.1:{P}/", f"http://{me}:{P}/", f"file://{T}/secret.txt"):
        said = rerouted(lent, session, to), rerouted(plain, t, to)
        check(f"a request led to {to[:24]}" + (" (a plain browser follows)" if SECRET in said[1] else ""), SECRET not in said[0], *said)
    seen = {}
    for c in (lent, plain):
        t = c.tab("about:blank")[1]
        c.events.clear()
        c("Network.enable", t)
        c("Page.navigate", t, url="https://www.google.com/")
        c.page(t, "https://www.google")
        seen[c is lent] = json.dumps(c.events).lower()
    check("no cookies in what the browser reports (a plain one does report them)",
          "network.responsereceived" in seen[True] and "set-cookie" not in seen[True] and "set-cookie" in seen[False], len(seen[True]), len(seen[False]))
    check("closing the browser", lent("Browser.close") == {} and straight("Browser.getVersion")["product"])

if PART == "tool":
    ab = shutil.which("agent-browser") or sys.exit("no agent-browser here")  # the tool our chats use

    def run(*args, port=LENT):
        done = subprocess.run([ab, "--session", f"lend-test-{port}", "--cdp", str(port), *args], capture_output=True, text=True, timeout=60, env=ENV)
        return (done.stdout + done.stderr).strip()

    page = "data:text/html,<title>Lent</title><h1>Hello</h1><input id=t><input type=file id=f><a id=d download=got.txt href='data:text/plain,from-the-web'>save</a><button onclick=\"document.title=t.value\">Go</button>"
    with open(f"{T}/there/up.txt", "w") as f:
        f.write("from-the-other-side")
    run("tab", "new", page)
    check("agent-browser: snapshot", 'button "Go"' in run("snapshot", "-i"))
    run("fill", "#t", "typed"), run("click", "button")
    check("agent-browser: fill and click", "typed" in run("get", "title"))
    said = run("upload", "#f", f"{T}/there/up.txt")
    check(f"agent-browser: upload", "from-the-other-side" in run("eval", "f.files[0] ? f.files[0].text() : 'none'"))
    said = run("download", "#d", f"{T}/there/got.txt")
    check(f"agent-browser: download ({said[:80]})", os.path.exists(f"{T}/there/got.txt") and "from-the-web" in open(f"{T}/there/got.txt").read())
    run("open", "data:text/html,<a id=n target=_blank href='https://example.com/#n'>new</a>"), run("click", "#n"), time.sleep(1)
    said = run("tab", "list")
    check("agent-browser: a link that opens a tab", "example.com/#n" in said and "#mine" not in said and "file:" not in said, said)
    run("tab", "close")
    c = straight.tab(page)[1]
    straight.page(c, "data:")
    straight("Runtime.evaluate", c, expression="d.href = 'data:text/plain,for-this-computer'; d.download = 'mine.txt'; d.click()", userGesture=True)
    until(lambda: os.path.exists(f"{browser.SAVED}/mine.txt"), 5)
    check("what a chat here downloads stays here", os.path.exists(f"{browser.SAVED}/mine.txt") and not os.path.exists(f"{T}/there/mine.txt"), os.listdir(T), os.path.isdir(browser.SAVED) and os.listdir(browser.SAVED))
    # (Chrome fetches an update of its own extensions there, as downloads.html)
    check("and nothing of theirs", [x for x in os.listdir(browser.SAVED) if not x.startswith("downloads.html")] == ["mine.txt"], os.listdir(browser.SAVED))
    run("tab", "new", page), run("download", "#d", f"{T}/there/again.txt"), run("tab", "close")
    check("agent-browser: one more download", os.path.exists(f"{T}/there/again.txt"))
    said = run("screenshot", f"{T}/there/shot.png")
    check("agent-browser: screenshot", os.path.exists(f"{T}/there/shot.png"), said)
    said = run("open", "https://example.com"), run("get", "url"), run("get", "text", "body")
    check("agent-browser: open, url, text", "example.com" in said[1] and "documentation examples" in said[2], *said)
    run("tab", "new", "about:blank", port=PLAIN), run("open", "https://example.com", port=PLAIN)
    for words in ("network requests", "console", "errors", "tab list", "back", "reload", "pdf /tmp/x.pdf", "set viewport 1200 800", "eval innerWidth", "wait 100", "scroll down 100", "hover body", "press Tab"):
        said, usual = run(*words.split()), run(*words.split(), port=PLAIN)
        check(f"agent-browser: {words}", "does not lend" not in said and ("\u2717" not in said or "\u2717" in usual) and (said == "1200" or "innerWidth" not in words), said, usual)
    check("agent-browser: cookies stay", "does not lend" in run("cookies", "get"))
    before = listed(straight)
    run("close"), run("close", port=PLAIN)
    check("the browser is still there", straight("Browser.getVersion")["product"] and mine in listed(straight))
    print("     after `close`:", len(before), "tabs, then", len(listed(straight)))
if PART == "tool":
    print("used:", sorted(x for x in used if x.split(".")[0] in ("Browser", "Target")))
print("refused:", *sorted(set(refused)), sep="\n  ")
sys.exit(f"{len(bad)} bad: {bad}" if bad else print("all right"))
