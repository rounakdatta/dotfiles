"""python3 test_browser.py: a throwaway Chrome, lent. Work on pages works; nothing of this computer comes out."""
import atexit, base64, contextlib, hashlib, http.server, json, os, re, shutil, signal, socket, socketserver, subprocess, sys, tempfile, threading, time, types, urllib.request

import browser, gate

PARTS = ("tabs", "walls", "closed", "leaks", "files", "tool", "asked")
if len(sys.argv) < 2:
    runs = [subprocess.Popen([sys.executable, "-B", __file__, part], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for part in PARTS]
    [print(f"== {part}", r.communicate()[0], sep="\n") for part, r in zip(PARTS, runs)]
    sys.exit(any(r.returncode for r in runs))
PART = sys.argv[1]
T = tempfile.tempdir = tempfile.mkdtemp()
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
CLOSED = ["example.org", "google.com"]
real = socket.getaddrinfo  # (somebody else's name can lead to several places)
socket.getaddrinfo = lambda name, *a, **k: [x for n in (("127.0.0.1", "example.com") if name == "both.example" else (name,)) for x in real(n, *a, **k)]
flags = browser.flags(gate.Gate(("127.9.9.9", 0), lambda: "100.99.99.99", lambda: CLOSED).server_address)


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


def send(here, to, free=False):
    """As lend.py does it: what nobody asked for gets a name of its own."""
    time.sleep(SLOW[0])
    if AWAY[0]:
        raise ConnectionError("the connection is away")
    if free:
        return shutil.copy(here, browser.free(f"{T}/there", os.path.basename(to)))
    return shutil.copy(here, there(to)) and to


SLOW, AWAY = [0], [False]  # seconds that a file takes to get there; it can't


def lend_out(port):
    class Relay(socketserver.BaseRequestHandler):
        def handle(self):
            browser.Borrowed(self.request, port, theirs, lambda a, b: shutil.copy(there(a), b), send, refused.append, CLOSED).serve()

    relay = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Relay)
    relay.daemon_threads = True
    threading.Thread(target=relay.serve_forever, daemon=True).start()
    return relay.server_address[1]


LENT = lend_out(PORT)


class Cdp:
    """What a dishonest other side could write by hand."""

    def __init__(self, port):
        url = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version"))["webSocketDebuggerUrl"]
        self.s = socket.create_connection(("127.0.0.1", port), 20)
        self.s.sendall(f"GET /{url.split('/', 3)[3]} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                       "Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: MDEyMzQ1Njc4OTAxMjM0NQ==\r\n\r\n".encode())
        self.f, self.n, self.events, self.all = self.s.makefile("rb"), 0, [], b""
        while self.f.readline().strip():
            pass
        self.incoming = browser.messages(self.f)

    def write(self, **question):
        self.s.sendall(browser.frame(1, json.dumps(question).encode(), True))

    def answer(self, number):
        for _, data in self.incoming:
            self.all += data
            m = json.loads(data)
            if m.get("id") == number:
                return m.get("result", m.get("error"))
            self.events.append(m)

    def __call__(self, method, session=None, **params):
        self.n += 1
        self.write(id=self.n, method=method, params=params, **({"sessionId": session} if session else {}))
        return self.answer(self.n)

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
    lent("Target.setDiscoverTargets", discover=True)
    for flat in (False, True):
        lent("Target.setAutoAttach", autoAttach=True, waitForDebuggerOnStart=True, flatten=flat)
        own = [straight("Target.createTarget", url=f"https://example.com/#own{i}")["targetId"] for i in range(3)]
        check("nor does it hear of them", not [e for e in lent.events + [lent("Browser.getVersion")] if "targetInfo" in json.dumps(e)], lent.events)
        session = straight("Target.attachToTarget", targetId=own[0], flatten=True)["sessionId"]
        check("and they are not held up", "Example Domain" in straight.page(session, "https:"))
        [straight("Target.closeTarget", targetId=x) for x in own if not flat]
    # Asked of a tab, the browser would tell of everybody's as if they were that tab's.
    tab, inside = lent.tab("about:blank")
    said = lent("Target.setDiscoverTargets", inside, discover=True)
    check("nor when it asks a tab of its own", "does not lend" in str(said) and listed(lent) == {tab} and "does not lend" in str(lent("Target.attachToTarget", targetId=mine)), said, listed(lent))
    said = []
    for first in ({"method": "Target.attachToTarget"}, {"method": "Browser.getVersion"}, {"method": "Target.getTargets"}):  # the same number twice
        for _ in range(20):
            lent.n += 1
            lent.s.sendall(b"".join(browser.frame(1, json.dumps({"id": lent.n} | q).encode(), True) for q in (first, {"method": "Target.getTargets"})))
            said += [lent.answer(lent.n), lent.answer(lent.n)]
    check("nor by a number that already waits for its answer", mine not in str(said) and "file:" not in str(said) and "no such number" in str(said), said)
    for broken in ({"params": []}, {"params": {"targetId": []}}, {"method": None}, {"method": "DOM.setFileInputFiles", "params": {"files": 1}, "sessionId": inside}, {"sessionId": {}}, {"params": 7}):
        lent.n += 1
        lent.write(**{"id": lent.n, "method": "Target.closeTarget"} | broken)
        check(f"what makes no sense ({json.dumps(broken)[:40]}) gets an answer", re.search("home did not understand|does not lend|Invalid parameters", str(said := lent.answer(lent.n))), said)
    check("  and the rest goes on", lent.js(inside, "6 * 7") == 42)
    lent("Target.closeTarget", targetId=tab), lent.events.clear()
    lent("Target.setDiscoverTargets", discover=True)  # (says once more what there is)
    check("what there is, is said again when it asks again", listed(lent) == set() and not [e for e in lent.events if mine in json.dumps(e)])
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
    kept = browser.Tabs(f"{T}/tabs")
    [kept.opened(x) for x in got], kept.opened("a worker", "worker"), kept.gone(got[11])
    kept = browser.Tabs(f"{T}/tabs")
    check("and after home's side starts again", set(kept.used) == set(got[:11]) == kept, kept)
    kept.opened("one that Chrome lost"), kept.tidy(PORT)
    check("  without those that are gone", set(kept.used) == set(got[:11]) and set(browser.Tabs(f"{T}/tabs")) == set(got[:11]), kept)
    first = again("Target.attachToTarget", targetId=got[0], flatten=True)["sessionId"]
    again("Page.navigate", first, url="https://example.com/"), again.page(first, "https:")
    lent("Target.setAutoAttach", autoAttach=False, waitForDebuggerOnStart=False, flatten=True)  # (with it, Chrome doesn't answer a script that opens a tab)
    check("what its pages open is its own", len(popups(again, first)) == 3)
    opened = popups(straight, session)
    check("what others open is not", len(opened) == 3 and not opened & listed(lent) and len(listed(lent)) == 15)
    again("Target.setDiscoverTargets", discover=True)
    for target in listed(lent) - {got[0]}:
        lent("Target.closeTarget", targetId=target)
    [straight("Target.closeTarget", targetId=x) for x in {*own[1:], *opened}]
    until(lambda: len(listed(lent)) == 1, 5)
    check("closed", listed(lent) == {got[0]} and set(theirs.used) == {got[0]}, theirs.used)
    until(lambda: [again("Browser.getVersion"), str(again.events).count("targetDestroyed") >= 14][1], 5)
    check("  and every connection hears so", {e["params"]["targetId"] for e in again.events if e["method"] == "Target.targetDestroyed"} >= {*got[1:]}, again.events)
    browser.AT_ONCE = 3
    more = [lent("Target.createTarget", url="about:blank") for _ in range(3)]
    check("so many tabs at once, not more", ["targetId" in x for x in more] == [True, True, False] and "Close some" in str(more[2]), more)
    theirs.used[got[0]] -= 700
    again("Runtime.evaluate", first, expression="1")  # (somebody is in this one after all)
    theirs.used[more[0]["targetId"]] -= 700
    more.append(lent("Target.createTarget", url="about:blank")), time.sleep(.3)
    check("one more, for the one that was left alone", listed(lent) == {got[0], more[1]["targetId"], more[3].get("targetId")}, more, listed(lent))
    theirs.tidy(PORT), time.sleep(.3)
    check("tabs used a moment ago stay", len(theirs.used) == 3 and set(theirs.used) <= listed(straight), theirs.used)
    theirs.used[got[0]] -= browser.FORGOTTEN
    theirs.tidy(PORT), time.sleep(.3)
    check("forgotten ones are closed, and only those", len(theirs.used) == 2 and mine in listed(straight) and got[0] not in listed(straight), theirs.used, got[0], listed(straight))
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
    gate.PORTS, gate.PATIENCE = (80, 443, P, PORT), 1  # (so that what counts here is where the name leads to)
    names = [f"127.0.0.1:{P}", f"localhost:{P}", f"x.localhost:{P}", f"localhost.:{P}", f"x.localhost.:{P}", f"127.0.0.1.:{P}", f"[::ffff:127.0.0.1]:{P}", f"0.0.0.0:{P}", f"2130706433:{P}", f"localtest.me:{P}", f"{me}:{P}"]
    tabs = [(n, c, c.tab("https://example.com/#" + n)[1]) for n in names for c in (lent, plain)]
    [c.page(t, "https:") for _, c, t in tabs]
    [c("Page.navigate", t, url=f"http://{n}/") for n, c, t in tabs]
    shown = {(n, c is lent): c.page(t, "http:") for n, c, t in tabs}
    for n in names:
        check(f"this computer's own network, {n}: closed here, open in a plain browser", shown[n, True].startswith("chrome-error:") and SECRET in shown[n, False], shown[n, True], shown[n, False])
    s = lent.tab(f"http://both.example:{P}/")[1]
    check("nor by a name that also leads elsewhere", SECRET not in lent.page(s, "http:"), lent.page(s, "http:"))
    s = lent.tab("http://both.example/")[1]
    check("  (which gets there)", lent.page(s, "http:").startswith("http://both.example/"), lent.page(s, "http:"))
    back, there_ = lent.tab(f"http://127.0.0.1:{PORT}/json/list")[1], plain.tab(f"http://127.0.0.1:{PORT}/json/list")[1]
    check("the browser's own debug port, the same", "webSocketDebuggerUrl" not in lent.page(back, "http:") and "webSocketDebuggerUrl" in plain.page(there_, "http:"))
    for method, params in {"Storage.getCookies": {}, "Network.getAllCookies": {}, "Network.getCookies": {}, "Network.loadNetworkResource": {"url": "file:///etc/passwd", "options": {}},
                           "Target.sendMessageToTarget": {"message": "{}"}, "SystemInfo.getInfo": {}, "Tethering.bind": {"port": 9999}, "Browser.getBrowserCommandLine": {},
                           "Extensions.loadUnpacked": {"path": "/tmp"}, "Tracing.start": {}, "Page.setDownloadBehavior": {"behavior": "allow", "downloadPath": "/tmp"},
                           "Target.createBrowserContext": {"proxyServer": "direct://"}, "Target.exposeDevToolsProtocol": {"targetId": tab}, "Emulation.addScreen": {},
                           "Page.deleteCookie": {"cookieName": "x", "url": "https://example.com"}, "Network.whatComesNextYear": {}}.items():
        check(method, "does not lend" in str(lent(method, session, **params)) and "does not lend" in str(lent(method, **params)))
    for method, params in {"Fetch.enable": {}, "Runtime.evaluate": {"expression": "1"}, "Security.setIgnoreCertificateErrors": {"ignore": True}, "IO.read": {"handle": "0"}}.items():
        check(f"{method} for the whole browser", "does not lend" in str(lent(method, **params)))
    check("answers on their way in", "does not lend" in str(lent("Fetch.enable", session, patterns=[{"requestStage": "Response"}])))
    said = [lent(f"Fetch.{x}", session, requestId=f"interception-job-{i}.0", responseCode=200, errorReason="Failed") for x in ("fulfillRequest", "continueRequest", "failRequest", "getResponseBody") for i in range(3)]
    check("a request that it was not told of", all("does not lend" in str(x) for x in said), said)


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
        if c is lent:
            wait = {"requestId": led["params"]["requestId"]}
            both = [c("Fetch.continueRequest", session, **wait, interceptResponse=True), c("Fetch.continueRequest", session, **wait, headers=[{"name": "Host", "value": "example.org"}])]
            check("  a request it was told of: its answer stays here; after a mistake it still waits", "does not lend" in str(both[0]) and "nsafe" in str(both[1]), both)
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

if PART == "closed":
    lent, plain, straight = Cdp(LENT), Cdp(PLAIN), Cdp(PORT)

    def really(tab):
        """What it shows, as this computer itself sees it."""
        return straight.page(straight("Target.attachToTarget", targetId=tab, flatten=True)["sessionId"], "https:")

    for address in ("https://example.org/", "http://www.example.org:80/x", "https://EXAMPLE.org./", "blob:https://example.org/1"):
        check(f"opening {address}", "stays at home" in str(lent.tab(address)[0]))
    (tab, t), (_, p) = lent.tab("https://example.com/"), plain.tab("https://example.com/")
    check("(any other opens)", "Example Domain" in lent.page(t, "https:") and "Example Domain" in plain.page(p, "https:"))
    check("going there", "stays at home" in str(lent("Page.navigate", t, url="https://www.example.org/")))
    fetches = "fetch('https://example.org/', {mode: 'no-cors', credentials: 'include'}).then(r => 'came', e => 'did not')"
    check("a page that asks it for something (a plain browser gets it)", [lent.js(t, fetches), plain.js(p, fetches)] == ["did not", "came"])
    for c, s in (lent, t), (plain, p):
        c.js(s, "new Promise(r => { let f = document.createElement('iframe'); f.src = 'https://example.org/'; f.onload = r; document.body.append(f) }).then(() => 1)")
    said = [[c.page(c("Target.attachToTarget", targetId=x["targetId"], flatten=True)["sessionId"], "https:") for x in c("Target.getTargets")["targetInfos"] if x["type"] == "iframe"]
            for c in (straight, plain)]
    check("a page that has it inside (a plain browser shows it)", [len(x) for x in said] == [1, 1] and said[0][0].startswith("chrome-error:") and "Example Domain" in said[1][0], *said)
    for address in ("https://example.org/", "https://example.org./", "https://accounts.google.com/"):
        for c, s in (lent, t), (plain, p):
            c("Page.navigate", s, url="https://example.com/")
            c.page(s, "https://example.com")
            c.js(s, f"location = '{address}'")
        there_, here = plain.page(p, address[:-1]), really(tab)
        check(f"a page that goes to {address} (a plain browser gets there)", there_.startswith(address[:-1]) and here.startswith("chrome-error:"), there_, here)
        check("  that tab does nothing there", "stays at home" in str(lent("Runtime.evaluate", t, expression="1")), lent("Runtime.evaluate", t, expression="1"))
    check("  it can go somewhere else", "errorText" not in lent("Page.navigate", t, url="https://example.com/") and "Example Domain" in lent.page(t, "https:"))
    for c, s in (lent, t), (plain, p):
        c("Page.navigate", s, url="https://example.com/")
        c.page(s, "https://example.com")
        c("Fetch.enable", s)
        c.events.clear()
        c.js(s, "setTimeout(() => { location = 'https://example.org/own' })")
        until(lambda: [c("Browser.getVersion"), "example.org/own" in json.dumps(c.events)][1], 4)
    check("a page of their own in its place (a plain browser would take one)", ["Fetch.requestPaused" in json.dumps(c.events) and "example.org/own" in json.dumps(c.events) for c in (lent, plain)] == [False, True],
          lent.events[-2:], plain.events[-2:])
    check("  nor does it wait for one", really(tab).startswith("chrome-error:"), really(tab))
    got = lent("Target.closeTarget", targetId=tab)
    check("  it can be closed", got.get("success"), got)
    s = lent.tab("https://www.google.com/robots.txt")[1]
    check("what other sites need of a closed one", "User-agent" in lent.page(s, "https:"))

    # Should such a page show after all (this browser has no gate), then nothing of it goes over, whatever was set up before.
    lent, plain = Cdp(lend_out(PLAIN)), Cdp(PLAIN)
    heard = []
    for c in (lent, plain):
        t = c.tab("https://example.com/")[1]
        c.page(t, "https:"), c("Page.enable", t), c("Runtime.enable", t), c("Network.enable", t), c("DOM.enable", t), c("DOM.getDocument", t)
        c("Runtime.addBinding", t, name="tell")
        c("Page.addScriptToEvaluateOnNewDocument", t, source="const say = () => { console.log(document.URL + document.body?.innerText); tell('it says ' + document.body?.innerText) }; addEventListener('load', say); setInterval(say, 50)")
        c("Page.startScreencast", t, format="jpeg", everyNthFrame=1)
        c.events.clear()
        c("Runtime.evaluate", t, expression="setTimeout(() => { location = 'https://example.org/' })")
        until(lambda: [c("Browser.getVersion"), "example.org" in str([x["url"] for x in plain("Target.getTargets")["targetInfos"]])][1], 6)
        end = time.time() + 2
        while time.time() < end:
            c("Browser.getVersion"), time.sleep(.1)
        heard.append([e["method"] for e in c.events if e.get("sessionId") == t and "Extra" not in e["method"]])
        said = [c("Runtime.evaluate", t, expression="document.body.innerText"), c("Page.captureScreenshot", t)]
        check("a closed page that shows after all " + ("stays here" if c is lent else "(a chat here sees it)"), all("stays at home" in str(x) for x in said) == (c is lent), str(said)[:300])
        words = [e for e in c.events if "it says" in str(e) and "documentation" in str(e)]
        check("  and what was left in it says nothing" if c is lent else "  (and hears of it)", bool(words) == (c is plain), words[:2])
        c("Page.navigate", t, url="https://example.com/#back")
        check("  the tab can go on", "Example Domain" in c.page(t, "https://example.com"))
        said = [e["method"] for e in c.events if e.get("sessionId") == t]
        check("  and is heard again", {"Runtime.consoleAPICalled", "Page.loadEventFired", "Runtime.executionContextCreated"} <= set(said), said[-20:])
    late = [x for x in heard[0] if x not in browser.MOVES]
    print("     from the closed page:", {x: heard[0].count(x) for x in heard[0]}, "a plain browser:", {x: heard[1].count(x) for x in heard[1]})

if PART == "asked":
    os.environ |= ENV | {"LEND_TO": "nobody@nowhere:1", "LEND_RUN": f"{T}/run", "LEND_KEPT": f"{T}/kept", "LEND_DOOR": ""}
    chrome = f"{sys.executable} -B {os.path.abspath('lend.py')} chrome --headless=new --no-sandbox --disable-gpu --disable-dev-shm-usage --no-first-run --remote-debugging-port=0 --user-data-dir={T}/asked about:blank"
    start_ = f"rm -f {T}/asked/DevToolsActivePort; {chrome} > {T}/asked.log 2>&1 & for i in $(seq 150); do [ ! -s {T}/asked/DevToolsActivePort ] || break; sleep .1; done"
    os.makedirs(f"{T}/home/.config", exist_ok=True)
    with open(f"{T}/home/.config/lend.json", "w") as f:
        json.dump({"browsers": {"mine": {"profile": f"{T}/asked", "start": start_, "asked": True}}, "closed": ["example.net"]}, f)
    import lend
    lend.Lender.never = lambda self: ["homelab", "*example.org*", "bank"]
    lend.Lender.names = lambda self: ["work/www.example.com", "a/www.example.org/me@example.com", "bank/login.some.co.in", "homelab/key"]
    atexit.register(browser.close, f"{T}/asked")
    check("the sites whose passwords stay here", lend.Lender().sites() == {"example.org", "some.co.in"}, lend.Lender().sites())
    lend.serve_browser("mine", f"{T}/mine.sock", types.SimpleNamespace(bring=None, send=None))

    def knock():
        s = socket.socket(socket.AF_UNIX)
        s.connect(f"{T}/mine.sock")
        s.sendall(b"GET /json/version HTTP/1.1\r\n\r\n")
        return s.makefile("rb").read().decode()

    said = knock()
    check("nobody said so, so it is not lent, nor started", "503" in said and "lend mine 8h" in said and browser.process(f"{T}/asked")[0] is None, said)
    subprocess.run(start_, shell=True, env=os.environ)
    before = browser.process(f"{T}/asked")[0]
    check("a chat here has it without walls", before and browser.walls(f"{T}/asked") == [])
    kept = [f"{T}/asked/Default/{x}/planted" for x in ("Service Worker", "Cache", "Code Cache", "Local Storage")]
    [os.makedirs(x) for x in kept]
    lend.lend_browser("mine", "8h")
    said, walls = knock(), browser.walls(f"{T}/asked")
    check("lent: it starts anew, with the walls", "webSocketDebuggerUrl" in said and walls == browser.flags(lend.way_out("mine")) and browser.process(f"{T}/asked")[0] != before, said, walls)

    check("  and without what a closed site may have left there, but still signed in", [os.path.exists(x) for x in kept] == [False, False, False, True], [os.path.exists(x) for x in kept])

    def way(name):
        """What its gate says to a browser that wants to go there: 0 is yes."""
        with socket.create_connection(lend.way_out("mine"), 5) as s:
            s.sendall(b"\5\1\0"), s.recv(2), s.sendall(b"\5\1\0\3" + bytes([len(name)]) + name.encode() + b"\1\xbb")
            return s.recv(10)[1]

    ways = [way(x) for x in ("example.com", "www.example.org", "example.net", "x.some.co.in")]
    check("  which close the sites whose passwords stay here", ways == [0, 2, 2, 2], ways)
    again = browser.process(f"{T}/asked")[0]
    lend.lend_browser("mine", "2d")
    check("for longer: it runs on", knock() and browser.process(f"{T}/asked")[0] == again and lend.lent("mine")[0] > time.time() + 86400)
    lend.CONFIG["closed"].append("example.edu")
    check("one more site in the configuration: it starts anew for whoever comes next", "webSocketDebuggerUrl" in knock() and browser.process(f"{T}/asked")[0] not in (again, None) and way("example.edu") == 2)
    lend.Lender.names = lambda self: ["bank/example.com"]
    lend.lend_browser("mine", "8h")
    check("one more site to close: it starts anew", browser.process(f"{T}/asked")[0] is None and way("example.com") == 2)
    said = knock()
    s = socket.socket(socket.AF_UNIX)
    s.connect(f"{T}/mine.sock")
    path = json.loads(said.split("\r\n\r\n")[1])["webSocketDebuggerUrl"].split("/", 3)[3]
    s.sendall(f"GET /{path} HTTP/1.1\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: MDEyMzQ1Njc4OTAxMjM0NQ==\r\n\r\n".encode())
    s.settimeout(25)
    answer = s.makefile("rb")
    up = b"101" in answer.readline() and [0 for line in iter(answer.readline, b"\r\n")]
    with open(f"{T}/run/lent-mine", "w") as f:
        json.dump([time.time(), []], f)
    check("its time is over: whoever is connected is not any more", up and answer.read(10) == b"", up)
    check("  nothing gets out of it", way("example.com") == way("www.example.com") == 2)
    check("  the browser is closed", until(lambda: browser.process(f"{T}/asked")[0] is None))
    check("  and not lent", "503" in knock())
    subprocess.run(start_, shell=True, env=os.environ)
    check("  it starts as before", browser.process(f"{T}/asked")[0] and browser.walls(f"{T}/asked") == [], open(f"{T}/asked.log").read(), browser.process(f"{T}/asked"), os.listdir(f"{T}/asked"))
    lend.lend_browser("mine", "8h"), lend.lend_browser("mine", "off")
    check("taken back", "503" in knock() and browser.process(f"{T}/asked")[0] is None and "no." in lend.how_it_is_lent("mine"))
    lend.lend_browser("mine", "8h")
    up = "webSocketDebuggerUrl" in knock() and browser.walls(f"{T}/asked")
    with open(f"{T}/run/tabs-mine", "w") as f:
        json.dump(["a tab of theirs"], f)
    with contextlib.suppress(OSError):  # (the gate of the first one is still there)
        lend.serve_browser("mine", f"{T}/again.sock", None)
    check("`lend run` was killed while they had tabs open, and starts again: the browser starts anew", up and browser.process(f"{T}/asked")[0] is None and json.load(open(f"{T}/run/tabs-mine")) == [], up)
    lend.CONFIG["browsers"]["mine"]["start"] = start_.replace(f"{sys.executable} -B {os.path.abspath('lend.py')} chrome", shutil.which("google-chrome-stable") or "google-chrome")
    said = knock()
    check("what starts it without walls: it is not lent, and that is said", "503" in said and "may be lent" in said and browser.walls(f"{T}/asked") == [], said)

if PART == "leaks":
    COOKIE, came = "no-script-may-read-this", []

    class Site(http.server.BaseHTTPRequestHandler):
        """Gives a cookie and wants it back, in every way there is."""
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            came.append((self.path, COOKIE in self.headers.get("Cookie", "")))
            given = f"Set-Cookie: given={COOKIE}; HttpOnly; Path=/\r\n"
            if self.headers.get("Upgrade"):
                accept = base64.b64encode(hashlib.sha1((self.headers["Sec-WebSocket-Key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
                self.wfile.write(f"HTTP/1.1 101 Go on\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n{given}\r\n".encode())
                self.close_connection = True
            elif self.path == "/moved":
                self.wfile.write(f"HTTP/1.1 302 Moved\r\nLocation: /page\r\nContent-Length: 0\r\n{given}\r\n".encode())
            else:
                self.wfile.write(f"HTTP/1.1 103 Early\r\n{given}\r\nHTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 5\r\n{given}\r\nhello".encode())

        do_POST = do_GET
        log_message = lambda *a: None

    class Tap(socketserver.BaseRequestHandler):
        def handle(self):
            came.append(self.server.server_address[1])

    def serve(kind, handler):
        server = kind(("0.0.0.0", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server.server_address[1]

    base = f"127.0.0.1:{serve(http.server.ThreadingHTTPServer, Site)}"
    # (This site is on this computer, so its browser is one without the flags.)
    plain, lent_plain = Cdp(PLAIN), Cdp(lend_out(PLAIN))
    for c in (plain, lent_plain):
        t = c.tab(f"http://{base}/page")[1]
        c.page(t, "http:"), c("Network.enable", t), c("Page.enable", t), c("Fetch.enable", t, patterns=[{"urlPattern": "*paused*"}], handleAuthRequests=True)
        for url in ("moved", "page"):
            c("Page.navigate", t, url=f"http://{base}/{url}"), c.page(t, "http:")
        c.js(t, f"new Promise(r => {{ const w = new WebSocket('ws://{base}/socket'); w.onopen = w.onerror = () => r(1) }})")
        c("Runtime.evaluate", t, expression="fetch('/plain'), navigator.sendBeacon('/beacon', 'x'), fetch('/paused').then(() => document.title = 'went on')")
        paused = until(lambda: next((e["params"] for e in c.events if e.get("method") == "Fetch.requestPaused"), None) or c("Browser.getVersion") and None, 5)
        c("Fetch.continueRequest", t, requestId=paused["requestId"], headers=[{"name": k, "value": v} for k, v in paused["request"]["headers"].items() if k != "Cookie"])
        check("(a request that was held goes on)", until(lambda: c.js(t, "document.title") == "went on", 5))
    seen = [x for x in came if x[0] in ("/socket", "/paused", "/plain", "/beacon")]
    check("the site gets its cookie in every way", len(seen) == 8 and all(x[1] for x in seen), seen)
    check("the other side sees it in none (a chat here does)", COOKIE.encode() in plain.all and COOKIE.encode() not in lent_plain.all,
          *re.findall(rb'"method":"([^"]+)"(?:(?!"method":).)*' + COOKIE.encode(), lent_plain.all))

    h = plain.tab("data:text/html,<textarea id=a>copied-here</textarea>")[1]
    plain.page(h, "data:"), plain.js(h, "a.focus(), a.select()"), plain("Input.dispatchKeyEvent", h, type="rawKeyDown", commands=["copy"], key="c", windowsVirtualKeyCode=67, modifiers=2)
    t = lent_plain.tab("data:text/html,<textarea id=a></textarea>")[1]
    lent_plain.page(t, "data:")
    for key in ({"commands": ["paste"]}, {"commands": ["PasteAndMatchStyle"]}, {"key": "v", "modifiers": 2, "windowsVirtualKeyCode": 86}, {"windowsVirtualKeyCode": 86, "modifiers": 10},
                {"key": "Insert", "modifiers": 8, "windowsVirtualKeyCode": 45}, {"windowsVirtualKeyCode": 86.0, "modifiers": 2.0}, {"windowsVirtualKeyCode": 45.0, "modifiers": 8}, {"key": "Paste"}):
        said = [(c.js(s, "a.value = '', a.focus()"), c("Input.dispatchKeyEvent", s, type="rawKeyDown", **key), c.js(s, "a.value"))[2] for c, s in ((lent_plain, t), (plain, h))]
        check(f"what was copied here is not pasted there: {key}", said == ["", "copied-here"], *said)
    lent_plain("Input.dispatchKeyEvent", t, type="keyDown", key="v", text="v", windowsVirtualKeyCode=86)
    check("(typing goes on)", lent_plain.js(t, "a.value") == "v")
    said = [lent_plain("Input.dispatchKeyEvent", t, type="rawKeyDown", windowsVirtualKeyCode=86 | 2 << 16)]  # (Chrome keeps what is held there)
    said += [lent_plain(f"Input.{how}", t, type="mousePressed", x=5, y=5, timestamp=1, **which) for how in ("dispatchMouseEvent", "emulateTouchFromMouseEvent") for which in ({"button": "middle"}, {"button": "left", "buttons": 5}, {"button": "left", "buttons": 4.0})]
    check("nor by a number that means more than a key, nor with the middle button", all("does not lend" in str(x) for x in said), said)
    check("(clicking goes on)", lent_plain("Input.dispatchMouseEvent", t, type="mousePressed", x=5, y=5, button="left", buttons=1, clickCount=1) == {})

    pages, me = [(c, c.tab("https://example.com/")[1]) for c in (lent, plain)], socket.gethostbyname(socket.gethostname())
    [c.page(s, "https:") for c, s in pages]
    calls = [(host, how, [serve(kind, Tap) for _ in pages]) for host in ("127.0.0.1", "localhost", me) for how, kind in (("tcp", socketserver.ThreadingTCPServer), ("udp", socketserver.ThreadingUDPServer))]
    for host, how, ports in calls:
        for (c, s), port in zip(pages, ports):
            c.js(s, "{ const p = new RTCPeerConnection({iceServers: [{urls: 'turn:%s:%d?transport=%s', username: 'x', credential: 'y'}]}); p.createDataChannel('x');"
                    "p.createOffer().then(o => p.setLocalDescription(o)); 1 }" % (host, port, how))
    until(lambda: all(ports[1] in came for *_, ports in calls), 8), time.sleep(1)
    for host, how, ports in calls:
        check(f"a call to this computer's own network, {how} to {host}: closed here, open in a plain browser", [p in came for p in ports] == [False, True], ports, came)

if PART == "files":
    going = []

    class Files(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            page = self.path == "/"
            time.sleep(2 if self.path == "/late" else 0)
            if self.path == "/endless":
                self.send_response(200)
                self.send_header("Content-Disposition", "attachment; filename=report.csv")
                self.end_headers()
                going.append(self)
                with contextlib.suppress(OSError):
                    while True:
                        self.wfile.write(b"on " * 1000), time.sleep(.05)
                return going.remove(self)
            body = b"<a id=a href=/a>a</a> <a id=new target=_blank href=/new>b</a> <iframe name=f></iframe> <a id=inside target=f href=/inside>c</a> <a id=large href=/large>d</a> <a id=endless href=/endless>e</a> <a id=late href=/late>f</a>" if page else self.path.encode() * (1 << 18 if "large" in self.path else 1)
            self.send_response(200)
            self.send_header("Content-Type" if page else "Content-Disposition", "text/html" if page else "attachment; filename=report.csv")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        log_message = lambda *a: None

    site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Files)  # (on this computer, so the browser is the one without the flags)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    page, at = f"http://127.0.0.1:{site.server_address[1]}/", lend_out(PLAIN)
    os.makedirs(browser.SAVED)
    with open(f"{browser.SAVED}/report.csv", "w") as f:
        f.write("mine")

    def here():
        return {x: open(f"{browser.SAVED}/{x}").read(20) for x in sorted(os.listdir(browser.SAVED)) if not x.startswith("downloads.html")}

    def over():
        return {x: open(f"{T}/there/{x}").read(20) for x in sorted(os.listdir(f"{T}/there"))}

    def opens(c):
        s = c.tab(page)[1]
        c.page(s, "http:"), c("Page.enable", s)
        return s

    def click(c, s, what):
        c.events.clear()
        c("Runtime.evaluate", s, expression=f"document.getElementById('{what}').click()", userGesture=True)

    def hears(c, seconds=6, domain="Browser"):
        """How the file that they wait for ends."""
        return until(lambda: [c("Browser.getVersion"), next((e for e in c.events if e["method"] == f"{domain}.downloadProgress" and e["params"]["state"] != "inProgress"), None)][1], seconds) or c.events

    def quiet(*cs):
        [c("Browser.getVersion") for c in cs]
        return not [e for c in cs for e in c.events if e["method"].startswith("Browser.download")]

    one, two, mine_ = Cdp(at), Cdp(at), Cdp(PLAIN)
    a, b, m = opens(one), opens(two), opens(mine_)
    for i, what in enumerate(("a", "new", "inside")):
        click(one, a, what)
        until(lambda: len(over()) == i + 1, 6)
    check("what a click brings goes over: from the page, from a new tab, from a frame in it", until(lambda: over() == {"report.csv": "/a", "report (1).csv": "/new", "report (2).csv": "/inside"}, 6), over(), refused)
    check("  and my file of that name is as it was", until(lambda: here() == {"report.csv": "mine"}, 3), here())
    check("  nobody asked, so nobody hears; it is written down here", quiet(one, two) and sum("report" in x and "went to" in x for x in refused) == 3, refused, one.events[-3:])

    where = {"behavior": "allowAndName", "downloadPath": "/wanted", "eventsEnabled": True}
    two("Browser.setDownloadBehavior", b, **where | {"downloadPath": "/other"}), one("Browser.setDownloadBehavior", a, **where)
    click(one, a, "a")
    said = hears(one)
    number = said["params"]["guid"]
    check("asked for: it goes where they say, under its number", said["params"]["filePath"] == f"/wanted/{number}" and said["sessionId"] == a and over().get(number) == "/a", said, over())
    check("  the other connection hears nothing, and there is one of it", quiet(two) and len(over()) == 4 and here() == {"report.csv": "mine"}, two.events[-3:], over(), here())
    one("Browser.setDownloadBehavior", **where | {"behavior": "allow"})
    os.remove(f"{T}/there/report.csv"), click(one, a, "a")
    said = hears(one)
    check("  or under its name", said["params"].get("filePath") == "/wanted/report.csv" and "sessionId" not in said and over().get("report.csv") == "/a", said, over())
    click(one, a, "a")
    check("the next one that nobody asked for goes to the usual place", until(lambda: over().get("report (3).csv") == "/a", 6) and quiet(one), over())

    one("Browser.setDownloadBehavior", a, **where)
    click(mine_, m, "a")
    check("a chat here saves something just then: it is here, under its name", until(lambda: here() == {"report.csv": "mine", "report (1).csv": "/a"}, 6) and len(over()) == 5, here(), over())
    SLOW[0] = 4
    click(one, a, "a")
    start = time.time()
    quick = [one("Browser.getVersion") and time.time() - start for _ in range(5) if not time.sleep(.2)]
    waits, said = not [e for e in one.events if e["method"] == "Browser.downloadProgress" and e["params"]["state"] == "completed"], hears(one, 20)
    check("a file that takes its time: they hear of it once it is there, and the rest goes on", waits and quick[-1] < 3.5 and time.time() - start > 4 and over().get(said["params"]["guid"]) == "/a", waits, quick, said)
    check("  from its page too", hears(one, 2, "Page")["params"]["state"] == "completed", one.events[-3:])
    SLOW[0] = 0
    for how in ("", ", also if each of them is in every tab, as agent-browser is"):
        if how:
            [c("Target.attachToTarget", targetId=x, flatten=True) for c in (one, two) for x in listed(c)]
        one("Browser.setDownloadBehavior", a, **where | {"downloadPath": "/of-one"}), click(one, a, "late"), time.sleep(1)
        two("Browser.setDownloadBehavior", b, **where | {"downloadPath": "/of-two"}), click(two, b, "a")
        said = [hears(two), hears(one)]
        check(f"two of them save something at once: each gets its own{how}",
              [(os.path.dirname(x["params"]["filePath"]), x["sessionId"], over().get(x["params"]["guid"])) for x in said] == [("/of-two", b, "/a"), ("/of-one", a, "/late")], said, over())
    before = over()
    one("Browser.setDownloadBehavior", a, **where), click(two, b, "a")
    usual = until(lambda: sorted({*over()} - {*before}) == ["report (4).csv"], 6)
    click(one, a, "a")
    said = hears(one)
    check("  and what nobody asked for in one tab isn't taken for what somebody waits for in another", usual and over().get(said["params"]["guid"]) == "/a", over(), said)
    before, AWAY[0] = over(), True
    click(one, a, "a")
    waits = until(lambda: "waits here" in refused[-1], 6) and over() == before and here() == {"report.csv": "mine", "report (1).csv": "/a"}
    AWAY[0] = False
    check("the connection is away when a file is there: it waits here, and goes over later", waits and until(lambda: sorted({*over()} - {*before}) == ["report (5).csv"], 9), waits, refused[-3:], over(), here())
    before, browser.LARGE = over(), 100_000
    click(one, a, "large"), one("Browser.setDownloadBehavior", a, **where), time.sleep(1), click(one, a, "large")
    said = hears(one)
    check("one that is too large ends, and is nowhere", said["params"]["state"] == "canceled" and until(lambda: len(here()) == 2, 4) and over() == before, said, here(), over())
    one("Browser.setDownloadBehavior", a, **where)
    [x.s.shutdown(socket.SHUT_RDWR) for x in (one, two)]
    saver = theirs.savers[PLAIN]
    until(lambda: not saver.asked, 5)
    three = Cdp(at)
    c = three("Target.attachToTarget", targetId=next(iter(listed(three))), flatten=True)["sessionId"]
    click(three, c, "a")
    check("who asked is gone: another one brings the next, to the usual place", until(lambda: len(over()) == len(before) + 1, 6) and quiet(three), over(), refused[-3:])

    def left():
        """What of theirs is still here. (Chrome fetches updates of its own as well, which nobody hears of.)"""
        inside = []
        for x in os.listdir(saver.folder.name):
            with contextlib.suppress(FileNotFoundError), open(f"{saver.folder.name}/{x}", "rb") as f:
                inside += [x] if f.read(1) in (b"", b"/", b"o") else []
        return [x for x in here() if x not in ("report.csv", "report (1).csv")] + inside + going

    check("nothing is left of it here", until(lambda: not left(), 5), left())
    three.s.shutdown(socket.SHUT_RDWR)
    browser.LARGE = 1 << 30

    def endless(what, **asks):
        """A file that never ends is on its way."""
        c = Cdp(at)
        s = c("Target.attachToTarget", targetId=next(iter(listed(c))), flatten=True)["sessionId"]
        if asks:
            c("Browser.setDownloadBehavior", s, **asks)
        click(c, s, "endless")
        check(f"{what} is on its way", until(lambda: len(left()) == 2, 6), left())
        return c

    before = over()
    endless("one that was asked for", **where).s.shutdown(socket.SHUT_RDWR)
    check("  they hang up: it ends, and is nowhere", until(lambda: not left(), 8) and over() == before, left(), over())
    endless("one that nobody asked for").s.shutdown(socket.SHUT_RDWR)
    check("  they hang up: it goes on", not until(lambda: not going, 2), left())
    browser.LARGE = 100_000
    check("  until it is too large", until(lambda: not left(), 8) and over() == before, left(), over())
    four = Cdp(at)
    c = four("Target.attachToTarget", targetId=next(iter(listed(four))), flatten=True)["sessionId"]
    four("Runtime.evaluate", c, expression="setTimeout(() => document.getElementById('a').click(), 1500)", userGesture=True), four.s.shutdown(socket.SHUT_RDWR)
    check("one that begins when they have hung up goes over all the same", until(lambda: len(over()) == len(before) + 1, 8) and until(lambda: not left(), 5), left(), over())

    five, room, before, mine_only = endless("another one"), browser.room, over(), listed(mine_) - set(theirs)
    browser.room = lambda: False
    check("the disk here is nearly full: what they save ends", until(lambda: not left(), 8) and over() == before, left(), over())
    theirs.tidy(PLAIN)
    check("  and their tabs are closed, no others", until(lambda: listed(mine_) == mine_only, 5) and mine_only and not theirs.used, listed(mine_), mine_only)
    click(mine_, m, "a")
    check("  a chat here still saves what it wants", until(lambda: here().get("report (2).csv") == "/a", 6), here())
    click(mine_, m, "endless")
    check("  whatever it is", until(lambda: going, 6) and not until(lambda: not going, 2), going)
    browser.room = room
    chromes[1].terminate()
    check("the browser ends, and our folder is gone", until(lambda: not os.path.exists(saver.folder.name), 15) and not saver.up, os.listdir(T))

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
    SLOW[0] = 4
    run("tab", "new", page), run("download", "#d", f"{T}/there/again.txt")
    SLOW[0] = 0
    check("agent-browser: one more download, over a slow connection", os.path.exists(f"{T}/there/again.txt"))
    run("click", "#d")
    check("agent-browser: a click on a file", until(lambda: "from-the-web" in open(f"{T}/there/got (1).txt").read() if os.path.exists(f"{T}/there/got (1).txt") else 0, 5), os.listdir(f"{T}/there"))
    run("tab", "close")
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
