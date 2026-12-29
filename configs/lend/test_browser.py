"""python3 test_browser.py: a throwaway Chrome, lent. Work on pages works; nothing of this computer comes out."""
import atexit, http.server, json, os, re, shutil, signal, socket, socketserver, subprocess, sys, tempfile, threading, time, urllib.request

import browser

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
refused = []


def there(path):
    return f"{T}/there/{os.path.basename(path)}"


class Relay(socketserver.BaseRequestHandler):
    def handle(self):
        browser.Borrowed(self.request, PORT, lambda a, b: shutil.copy(there(a), b), lambda a, b: shutil.copy(a, there(b)), refused.append).serve()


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
check("(this computer's own chat can open a file)", any(t["url"].startswith("file:") for t in straight("Target.getTargets")["targetInfos"]))
files = [t["targetId"] for t in straight("Target.getTargets")["targetInfos"] if t["url"].startswith("file:")]
check("a file open here is not in the lent list", not any(t["targetId"] in files for t in lent("Target.getTargets")["targetInfos"]))
check("nor in the short list", SECRET[:4] not in request("GET", "/json/list") and "file:" not in request("GET", "/json/list"))
check("and cannot be taken", "does not lend" in str(lent("Target.attachToTarget", targetId=files[0], flatten=True)))
lent("Target.setAutoAttach", autoAttach=True, waitForDebuggerOnStart=False, flatten=True)
check("no file comes with all tabs at once", not any("file:" in json.dumps(e) for e in lent.events))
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
                       "Extensions.loadUnpacked": {"path": "/tmp"}, "Tracing.start": {}, "Page.setDownloadBehavior": {"behavior": "allow", "downloadPath": "/tmp"}}.items():
    check(method, "does not lend" in str(lent(method, session, **params)))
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

if ab := shutil.which("agent-browser"):  # the tool our chats use
    def run(*args):
        done = subprocess.run([ab, "--session", f"lend-test-{os.getpid()}", "--cdp", str(LENT), *args], capture_output=True, text=True, timeout=60, env=ENV)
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
    said = run("screenshot", f"{T}/there/shot.png")
    check("agent-browser: screenshot", os.path.exists(f"{T}/there/shot.png"))
    said = run("open", "https://example.com"), run("get", "url"), run("get", "text", "body")
    check("agent-browser: open, url, text", "example.com" in said[1] and "documentation examples" in said[2], *said)
    for words in ("network requests", "console", "errors", "tab list", "back", "reload", "pdf /tmp/x.pdf", "set viewport 1200 800", "wait 100", "scroll down 100", "hover body", "press Tab"):
        said = run(*words.split())
        check(f"agent-browser: {words}", "does not lend" not in said and "✗" not in said)
        if bad and words in bad[-1]:
            print("     ", said[:200])
    check("agent-browser: cookies stay", "does not lend" in run("cookies", "get"))
    run("tab", "close"), run("close")
    check("the browser is still there", straight("Browser.getVersion")["product"])
print("\nrefused:", sorted({x.split(":")[0] for x in refused}))
sys.exit(f"{len(bad)} bad: {bad}" if bad else print("all right"))
