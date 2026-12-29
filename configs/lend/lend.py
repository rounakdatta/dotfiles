#!/usr/bin/env python3
"""lend: what this computer lends to another one of mine, over a connection that only this side opens.

  lend run          keeps it up, and the notes on both sides the same (the agentfest image starts this)
  lend status       is it up, when were the notes last the same, which passwords were asked for
  lend ssh [CMD…]   a shell or one command over there
  lend open         opens its disk, which is locked after every start; `run` does it by itself when it may (disk.py)
  lend spare        what is kept here of the work that exists only there; `lend spare restore DIR` brings it back (spare.py)
  lend personal 8h  lends the browser of that name for so long (30m, 8h, 2d), or takes it back (off)
  lend chrome …     Chrome; with the profile of a browser below it starts so that it may be lent (`lent-chrome`)

For as long as it stands, the other one has (borrow.py is its side):
  - passwords, one at a time and by name. Never those listed in the entry lend/never or lend's own, nor
    more than so many different ones an hour. What was asked is written down here.
  - the browsers this computer is signed in with, to work in web pages (browser.py). Cookies stay here, and
    this computer's network and the sites that open it are closed in them (gate.py). One that is `asked` for
    is lent only after `lend <its name> 8h`; then every site whose password never leaves here is closed too.
  - the private sites, whose address is that of LEND_DOOR, and the services in LEND_SERVICES.
Nothing there can open anything here by itself: hanging up ends all of it. And nothing comes back from
there but what was asked for, a copy of the work, and the notes on work: the others go there and never
return, because the chats here do what their notes say.

Without LEND_TO there is nobody to lend to; `lend run` then only keeps the copies of the notes, which
the nightly backup takes along.
"""
import collections, contextlib, fcntl, fnmatch, http.server, json, os, re, shlex, signal, socket, socketserver, subprocess, sys, tempfile, threading, time

import browser, disk, gate, notes, spare

HOME = os.path.expanduser("~")
CONFIG = {"neverEntry": "lend/never", "disk": "", "anHour": 30, "every": 15, "browsers": {}, "closed": [], "bothWays": ["-work"]}
try:
    with open(f"{HOME}/.config/lend.json") as f:
        CONFIG |= json.load(f)
except FileNotFoundError:
    pass
TO = os.environ.get("LEND_TO", "")  # user@address:port
RUN = os.environ.get("LEND_RUN", f"{HOME}/.cache/lend")  # sockets, and what the other side must not need after a restart
AWAY = os.environ.get("LEND_AWAY", "/home/rounak/.cache/lend")  # the same folder over there
AWAY_KEPT = "/home/rounak/.local/share/lend"  # and there, the notes' copies
LOG = f"{notes.KEPT}/asked.log"


def log(*words):
    print(time.strftime("%F %T"), re.sub(r"[^ -~]", "?", " ".join(map(str, words)))[:500], flush=True)


# -- passwords -------------------------------------------------------------------------------------

class Lender:
    """Answers one question a connection: a line of JSON, answered by a line of JSON and then the content."""

    top = os.path.realpath(f"{HOME}/.password-store")

    def __init__(self):
        self.recent = collections.OrderedDict()  # entry -> when it was first asked for, this hour
        self.written = {}  # question and answer -> when it was written down, this hour
        self.one_by_one = threading.Lock()  # so that no number of questions keeps this computer busy

    @staticmethod
    def store(*args, body=None, timeout=25):
        env = {**os.environ, "PASSWORD_STORE_GPG_OPTS": "--pinentry-mode=error"}  # (locked: say so, don't wait)
        return subprocess.run(["pass", *args], input=body, capture_output=True, timeout=timeout, env=env)

    def never(self):
        """The patterns that stay here. Unless they can be read, nothing is lent."""
        got = self.store("show", CONFIG["neverEntry"])
        if got.returncode:
            raise PermissionError("home's passwords are locked, or its list of those to keep is gone. Run festie-unlock at home")
        return [os.path.dirname(CONFIG["neverEntry"]), CONFIG["disk"] or "-", *(x.strip() for x in got.stdout.decode().splitlines() if x.strip() and not x.startswith("#"))]

    @staticmethod
    def kept(patterns, name):
        low = name.lower()
        return any(fnmatch.fnmatchcase(low, p.lower()) or low.startswith(p.lower().rstrip("/*") + "/") for p in patterns)

    def names(self):
        return (os.path.relpath(os.path.join(d, f), self.top)[:-4] for d, _, fs in os.walk(self.top) for f in fs if f.endswith(".gpg"))

    def sites(self):
        """Where the passwords that stay here are for, by the names of their entries: of my own domain that site, else all of it."""
        patterns, mine, out = self.never(), os.environ.get("LEND_DOOR", "-").partition(".")[2], set()
        for name in (x.lower() for x in self.names() if self.kept(patterns, x)):
            for site in re.findall(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", re.sub(r"[^/\s]+@[^/\s]+", "", name)):
                parts = site.split(".")
                country = len(parts[-1]) == 2 and parts[-2] in ("co", "com", "gov", "org", "net", "ac", "edu", "nic")  # (as in co.in)
                out.add(site if mine and site.endswith(f".{mine}") else ".".join(parts[-3 if country else -2:]))
        return out

    def entry(self, name):
        """The file of an entry that may be lent. Its real path decides, whatever way it was written."""
        path = os.path.realpath(f"{self.top}/{name}.gpg")
        if not name or name[0] in "-/" or any(ord(c) < 32 for c in name) or not path.startswith(self.top + "/"):
            raise PermissionError("that is not the name of an entry")
        patterns = self.never()
        if self.kept(patterns, name) or self.kept(patterns, os.path.relpath(path, self.top)[:-4]):
            raise PermissionError("home does not lend this one")
        return path

    def count(self, path):
        now = time.time()
        while self.recent and now - next(iter(self.recent.values())) > 3600:
            self.recent.popitem(last=False)
        if path not in self.recent and len(self.recent) >= CONFIG["anHour"]:
            raise PermissionError(f"{len(self.recent)} different passwords within an hour. Home waits until that has calmed down")
        self.recent.setdefault(path, now)

    def answer(self, ask, body):
        what, name = ask["do"], str(ask.get("name", "")).strip("/")
        if what == "names":
            patterns = self.never()
            return "\n".join(sorted(n for n in self.names() if not self.kept(patterns, n))).encode()
        if what not in ("show", "insert"):
            raise PermissionError("home does not know that question")
        path = self.entry(name)
        if what == "insert" and os.path.exists(path):  # what is there already is changed at home only
            raise PermissionError("there is one already. Change it at home")
        if what == "show" and not os.path.isfile(path):
            raise PermissionError("it is not in the password store")
        self.count(path)
        got = self.store("show", name) if what == "show" else self.store("insert", "-m", name, body=body)
        if got.returncode:
            raise PermissionError(got.stderr.decode().strip().split("\n")[-1] or "pass failed")
        return got.stdout if what == "show" else b""

    def write_down(self, asked, problem):
        """Each question with its answer once an hour, so that no number of them fills this disk or hides another."""
        now = time.time()
        self.written = {x: when for x, when in self.written.items() if now - when < 3600}
        if (asked, problem) not in self.written and (not problem or len(self.written) < 200):
            self.written[asked, problem] = now
            with open(LOG, "a") as f:
                f.write(f"{time.strftime('%F %T')} {asked} {'no: ' + problem if problem else 'given'}\n")

    def serve(self, path):
        lender = self

        class Question(socketserver.StreamRequestHandler):
            timeout = 40

            def handle(self):
                asked, problem, content = "", None, b""
                try:
                    ask = json.loads(self.rfile.readline(65536))
                    asked = re.sub(r"[\0-\x1f]", "?", f"{ask['do']} {ask.get('name', '')}")[:200]
                    body = self.rfile.read(max(0, min(int(ask.get("bytes", 0)), 1 << 20)))
                    with lender.one_by_one:
                        content = lender.answer(ask, body)
                except PermissionError as e:
                    problem = str(e)
                except Exception as e:  # a broken question must not end the service
                    problem = f"home did not understand ({type(e).__name__})"
                with lender.one_by_one:
                    lender.write_down(asked, problem)
                with contextlib.suppress(OSError):  # (it may have hung up)
                    self.wfile.write(json.dumps({"no": problem} if problem else {"ok": True}).encode() + b"\n" + content)

        listen(path, Question)


# -- browsers --------------------------------------------------------------------------------------

def door():
    """The private sites' address; every private name leads to it."""
    return socket.gethostbyname(os.environ["LEND_DOOR"]) if os.environ.get("LEND_DOOR") else ""


def lent(which):
    """Until when, and which sites are closed in it."""
    if not CONFIG["browsers"][which].get("asked"):
        return float("inf"), CONFIG["closed"]
    try:
        with open(f"{RUN}/lent-{which}") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return 0, []


def way_out(which):
    """The address of the gate of this browser (gate.py)."""
    return "127.9.9.9", 9321 + sorted(CONFIG["browsers"]).index(which)


def lend_browser(which, how_long):
    """From now on, for so long. It starts anew if it runs without walls, or has a page of what is closed from now on."""
    said = re.fullmatch(r"(\d+)([mhd])", how_long)
    if not CONFIG["browsers"][which].get("asked") or not said and how_long != "off":
        sys.exit(__doc__)
    until = time.time() + int(said[1]) * {"m": 60, "h": 3600, "d": 86400}[said[2]] if said else 0
    before, closed = lent(which)[1], sorted({*CONFIG["closed"], *Lender().sites()}) if until else []
    os.makedirs(RUN, mode=0o700, exist_ok=True)
    with open(f"{RUN}/lent-{which}.new", "w") as f:
        json.dump([until, closed], f)
    os.replace(f"{RUN}/lent-{which}.new", f"{RUN}/lent-{which}")
    profile = os.path.expanduser(CONFIG["browsers"][which]["profile"])
    if browser.walls(profile) != (browser.flags(way_out(which)) if until else []) or set(closed) - set(before):
        browser.close(profile)
    print(how_it_is_lent(which))


def how_it_is_lent(which):
    until = lent(which)[0]
    return f"{which}: " + ("always" if until == float("inf") else f"until {time.strftime('%a %H:%M', time.localtime(until))}" if until > time.time() else f"no. `lend {which} 8h` lends it for 8 hours")


def serve_browser(which, path, connection):
    b, tabs, starting, here = CONFIG["browsers"][which], browser.Tabs(), threading.Lock(), set()
    profile, flags = os.path.expanduser(b["profile"]), browser.flags(way_out(which))

    def closed():
        until, sites = lent(which)
        if time.time() > until:
            raise PermissionError(f"home lends this browser only when Rounak says so there, in any chat: `lend {which} 8h`")
        return sites

    class Relay(socketserver.BaseRequestHandler):
        def handle(self):
            one = None
            try:
                with starting:
                    sites = closed()
                    port = browser.running(profile, flags)
                    if port is None:
                        log("starting the browser", which)
                        subprocess.run(b["start"], shell=True, capture_output=True, timeout=90)
                        port = browser.running(profile, flags)
                if port is None:
                    raise ConnectionError("it does not start")
                one = browser.Borrowed(self.request, port, tabs, connection.bring, connection.send, lambda x: log(f"browser {which}:", x), sites)
                here.add(one)
                one.serve()
            except (OSError, ValueError, subprocess.SubprocessError) as e:
                log(f"browser {which}:", e)
                with contextlib.suppress(OSError):
                    self.request.settimeout(5)
                    self.request.recv(65536)  # (left unread, it would cut the answer off)
                    self.request.sendall(f"HTTP/1.1 503 Not lent\r\nConnection: close\r\n\r\n{e}\n".encode())
            finally:
                here.discard(one)

    def tidy():
        while True:
            time.sleep(10)
            try:
                if time.time() > lent(which)[0]:
                    [one.hang_up() for one in list(here)]
                    if browser.walls(profile):
                        log("no longer lent:", which)
                        browser.close(profile)
                if tabs.used and (port := browser.running(profile, [])):
                    tabs.tidy(port)
                elif tabs.used:
                    tabs.clear(), tabs.used.clear()  # (that browser is gone, and they with it)
            except OSError as e:
                log(f"browser {which}:", e)

    gate.Gate(way_out(which), door, closed)
    listen(path, Relay)
    threading.Thread(target=tidy, daemon=True).start()


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 32

    def __init__(self, *args):
        super().__init__(*args)
        self.room = threading.BoundedSemaphore(60)  # connections at once; the next one waits

    def process_request(self, *args):
        self.room.acquire()
        super().process_request(*args)

    def process_request_thread(self, *args):
        try:
            super().process_request_thread(*args)
        finally:
            self.room.release()


def listen(path, handler):
    if os.path.exists(path):
        os.remove(path)
    old = os.umask(0o177)
    server = Server(path, handler)
    os.umask(old)
    threading.Thread(target=server.serve_forever, daemon=True).start()


# -- the connection --------------------------------------------------------------------------------

def ssh_options():
    user_at, port = TO.rsplit(":", 1)
    address = user_at.split("@")[-1]
    known = f"{RUN}/known_hosts"
    with open(known, "w") as f:
        f.write(f"[{address}]:{port} {os.environ['LEND_HOST_KEY']}\n")
    return ["-p", port, "-i", os.path.expanduser(os.environ.get("LEND_KEY", "~/.ssh/lend")), "-S", f"{RUN}/connection",
            "-F", "none", "-o", "IdentitiesOnly=yes", "-o", f"UserKnownHostsFile={known}", "-o", "StrictHostKeyChecking=yes",
            "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3",
            "-o", "LogLevel=ERROR"], user_at


def forwards():
    """What the other side finds, and what each leads to here."""
    out = [(f"{AWAY}/home.sock", f"{RUN}/ask.sock")]
    out += [(f"127.0.0.1:{port}", f"{RUN}/browser-{which}.sock") for which, port in browser_ports().items()]
    if address := door():
        out.append((f"{address}:443", f"{address}:443"))
    out += [service.split("=") for service in os.environ.get("LEND_SERVICES", "").split()]
    return out


def browser_ports():
    return {which: 9331 + i for i, which in enumerate(sorted(CONFIG["browsers"]))}


class Connection:
    def __init__(self):
        self.options, self.to = ssh_options()

    def open(self):
        """Dials and lends. Returns the process, or None if it did not get through."""
        subprocess.run(["ssh", *self.options, "-O", "exit", self.to], capture_output=True)
        args = [x for there, here in forwards() for x in ("-R", f"{there}:{here}")]
        self.said = open(f"{RUN}/ssh.log", "w+")
        p = subprocess.Popen(["ssh", "-N", "-M", *self.options, *args, self.to], stdin=subprocess.DEVNULL, stdout=self.said, stderr=self.said)
        for _ in range(60):
            if p.poll() is not None:
                return None
            if subprocess.run(["ssh", *self.options, "-O", "check", self.to], capture_output=True).returncode == 0:
                return p
            time.sleep(.25)
        p.kill()
        return None

    def trouble(self):
        self.said.flush()
        with open(f"{RUN}/ssh.log") as f:
            return f.read().strip().replace("\n", "; ")

    def command(self, *args):
        return ["ssh", *self.options, "-o", "ControlMaster=no", self.to, *args]

    def receive(self, command, f, most, timeout=300):
        """Runs a command there and writes what it says into a file, but no more than `most`. Returns how much.
        ValueError: the command failed. ConnectionError: it was never there, or is gone."""
        with tempfile.TemporaryFile() as wrong:
            p = subprocess.Popen(self.command(command), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=wrong)
            late, left = threading.Timer(timeout, p.kill), most
            late.start()
            try:
                while left > 0 and (part := p.stdout.read(min(left, 1 << 20))):
                    f.write(part)
                    left -= len(part)
                p.stdout.close()  # (whoever says more than that hears nothing any more)
                if p.wait() and left:
                    wrong.seek(0)
                    said = wrong.read(4096).decode(errors="replace").strip()[-200:] or f"{command.split()[0]} ended with {p.returncode}"
                    raise (ConnectionError if p.returncode in (255, -signal.SIGKILL) else ValueError)(said)
            finally:
                late.cancel()
                p.kill()
        return most - left

    def bring(self, there, here, most=300 << 20):
        with open(here, "wb") as f:
            if self.receive(f"cat -- {shlex.quote(there)}", f, most) == most:
                raise ConnectionError("too large")

    def send(self, here, there):
        with open(here, "rb") as f:
            folder = shlex.quote(os.path.dirname(there))
            subprocess.run(self.command(f"mkdir -p {folder} && cat > {shlex.quote(there)}"), stdin=f, check=True, capture_output=True, timeout=300)

    def tell(self):
        """The other side's list of the browsers it can use: profile folder, port."""
        lines = "".join(f"{os.path.basename(CONFIG['browsers'][w]['profile'])} {port}\n" for w, port in browser_ports().items())
        subprocess.run(self.command(f"cat > {AWAY}/browsers"), input=lines.encode(), check=True, capture_output=True, timeout=30)


class NotesThere:
    """The other side's half of the notes, for as long as this connection stands."""

    def __init__(self, connection):
        self.connection = connection
        self.helper = subprocess.Popen(connection.command("lend-notes"), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.same = {}  # folder -> the commit both had
        self.url = f"ssh://{connection.to}:{TO.rsplit(':', 1)[1]}"
        self.env = {**notes.ENV, "GIT_SSH_COMMAND": " ".join(["ssh", *connection.options, "-o", "ControlMaster=no"])}

    def ask(self, *words):
        self.helper.stdin.write(" ".join(words) + "\n")
        self.helper.stdin.flush()
        out = {}
        while (line := self.helper.stdout.readline().strip()) != ".":
            if not line:
                raise ConnectionError("the other side's notes helper is gone")
            name, *commit = line.split()
            if "/" in name:  # (it is theirs, and would lead to other notes here)
                raise ConnectionError(f"not a folder of notes: {name!r:.100}")
            out[name] = commit[0] if commit else ""
        return out

    def sync(self, mine):
        there = self.ask("take")
        root = HOME.replace("/", "-")
        for name in sorted(set(mine) | set(there)):
            both = any(name == root + x or name.startswith(root + x + "-") for x in CONFIG["bothWays"])
            if name not in mine:
                if not both:
                    continue
                mine[name] = notes.notes(name)
            here = mine[name].take()
            if here and here == self.same.get(name) and (not both or here == there.get(name)):
                continue
            url = f"{self.url}{AWAY_KEPT}/notes/{name}/copy"
            run = lambda *a: subprocess.run(["git", "-C", mine[name].copy, *a], capture_output=True, text=True, env=self.env, timeout=120)
            if both and there.get(name):
                got = run("fetch", "-q", url, "+main:refs/remotes/away")
                if got.returncode:
                    raise ConnectionError(got.stderr.strip()[-200:])
                here = mine[name].merge("refs/remotes/away")
            if not here:
                continue
            if not there.get(name):
                self.ask("take", name)  # makes the folder
            got = run("push", "-q", url, "+main:refs/heads/from-home")
            if got.returncode:
                raise ConnectionError(got.stderr.strip()[-200:])
            if self.ask("merge", name).get(name) == here or not both:
                self.same[name] = here


STATUS = f"{notes.KEPT}/status.json"


def read_status():
    try:
        with open(STATUS) as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


def write_status(one_at_a_time=threading.Lock(), **what):
    with one_at_a_time:
        with open(f"{STATUS}.new", "w") as f:
            json.dump(read_status() | what, f)
        os.replace(f"{STATUS}.new", STATUS)


class How(http.server.BaseHTTPRequestHandler):
    """For the monitoring, which tells me: when the notes were last the same on both sides, when all
    of the work there was last copied, and how much others did to the other computer (disk.py)."""

    def do_GET(self):
        its_disk = the_disk()
        s = read_status()
        said = json.dumps({"same": s.get("same"), "spared": s.get("whole"), "others": len(its_disk.known()["others"]) if its_disk else 0}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(said)))
        self.end_headers()
        self.wfile.write(said)

    log_message = lambda *_: None


def keep_spare(connection, p):
    """Once an hour, for as long as this connection stands, a copy of the work that exists only there."""
    copy = spare.Spare(connection.receive)
    while p.poll() is None:
        if time.time() - read_status().get("spared", 0) > 3600:
            try:
                files = copy.fetch()
                write_status(spared=time.time(), spare=[f"{files} files came, {copy.came / 1e6:.1f} MB", *(f"NOT copied: {x}" for x in copy.trouble)])
                if not copy.trouble:
                    write_status(whole=time.time())
            except Exception as e:  # (what it says is theirs, so it can be anything)
                write_status(spare=[f"{type(e).__name__}: {e}"])
                time.sleep(600)
        time.sleep(20)


def run():
    os.makedirs(RUN, mode=0o700, exist_ok=True)
    os.makedirs(notes.KEPT, exist_ok=True)
    only = open(f"{RUN}/lock", "w")
    fcntl.flock(only, fcntl.LOCK_EX)  # one at a time; the next waits for its turn
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    mine, wait = {}, 2

    def all_mine():
        mine.update({n: notes.notes(n) for n in notes.folders() if n not in mine})
        return mine

    if not TO:
        log("nobody to lend to: only keeping the copies of the notes")
        while True:
            for n in all_mine().values():
                n.take()
            write_status(kept=time.time())
            time.sleep(60)
    connection, its_disk, looked = Connection(), the_disk(), 0
    Lender().serve(f"{RUN}/ask.sock")
    if port := os.environ.get("LEND_STATUS_PORT"):
        threading.Thread(target=http.server.ThreadingHTTPServer(("", int(port)), How).serve_forever, daemon=True).start()
    for which in CONFIG["browsers"]:
        serve_browser(which, f"{RUN}/browser-{which}.sock", connection)
    while True:
        p = connection.open()
        if p is None:
            write_status(up=False, trouble=connection.trouble(), disk=tend(its_disk.open) if its_disk else "")
            for n in all_mine().values():  # meanwhile the copies go on
                n.take()
            time.sleep(wait)
            wait = min(wait * 2, 60)
            continue
        log("connected", connection.trouble())
        wait, there = 2, None
        write_status(up=True, since=time.time(), trouble=connection.trouble())
        try:
            connection.tell()
            there = NotesThere(connection)
            threading.Thread(target=keep_spare, args=(connection, p), daemon=True).start()
            while p.poll() is None:
                if spare.room():
                    there.sync(all_mine())
                    write_status(same=time.time(), full=False)
                else:
                    write_status(full=True)
                if its_disk and time.time() - looked > 3600:
                    looked = time.time()
                    write_status(disk=tend(lambda: "open" + "".join(f"\n  {x}" for x in its_disk.look())))
                time.sleep(CONFIG["every"])
        except (ConnectionError, OSError, ValueError, subprocess.SubprocessError) as e:
            log("lost:", e)
            write_status(up=False, trouble=str(e))
        finally:
            for q in (there and there.helper, p):
                if q and q.poll() is None:
                    q.terminate()
            time.sleep(wait)


def the_disk():
    return disk.Disk(CONFIG["disk"], Lender.store, notes.KEPT, RUN) if CONFIG["disk"] else None


def tend(what):
    try:
        return what()
    except (disk.Closed, OSError, ValueError, subprocess.SubprocessError) as e:
        return str(e)
    except KeyError as e:
        return f"{CONFIG['disk']} has no line {e}"


def status():
    s = read_status()
    if not s:
        return print("it has never run here")
    ago = lambda t: f"{int(time.time() - t)} s ago" if time.time() - t < 120 else f"{int((time.time() - t) / 60)} min ago"
    print("up" if s.get("up") else "NOT up", f"since {ago(s['since'])}" if s.get("up") and s.get("since") else "", s.get("trouble") or "")
    if s.get("full"):
        print("THIS disk is nearly full, so nothing comes over from there")
    if s.get("disk"):
        print("its disk:", s["disk"])
    print("browsers lent:", *map(how_it_is_lent, sorted(CONFIG["browsers"])), sep="\n  ")
    if s.get("same"):
        print("notes the same on both sides:", ago(s["same"]))
    if s.get("spare"):
        print("a copy of the work there:", ago(s["spared"]) if s.get("spared") else "none yet", *s["spare"], sep="\n  ")
    try:
        with open(LOG) as f:
            today = [x for x in f if x.startswith(time.strftime("%F"))]
        print("passwords asked for today:", len(today), *(["  " + x.strip() for x in today[-5:]] if today else []), sep="\n" if today else " ")
    except FileNotFoundError:
        pass


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) > 1 else "status"
    if what == "run":
        run()
    elif what == "status":
        status()
    elif what == "chrome":  # (any other profile starts as always, and so does this one if there is no gate: it is not lent then)
        for which, b in CONFIG["browsers"].items() if TO else ():
            if f"--user-data-dir={os.path.expanduser(b['profile'])}" in sys.argv and lent(which)[0] > time.time() and gate.up(way_out(which)):
                sys.argv[2:2] = browser.flags(way_out(which))
        os.execvp("google-chrome-stable", ["google-chrome-stable", *sys.argv[2:]])
    elif what in CONFIG["browsers"] and len(sys.argv) == 3:
        try:
            lend_browser(what, sys.argv[2])
        except PermissionError as e:
            sys.exit(str(e))
    elif what == "open":
        os.makedirs(RUN, mode=0o700, exist_ok=True)
        print(tend(lambda: the_disk().open("--it-was-me" in sys.argv)))
    elif what == "spare":
        spare.restore(os.path.abspath(sys.argv[3])) if sys.argv[2:3] == ["restore"] and sys.argv[3:] else spare.show()
    elif what == "ssh":
        c = Connection()
        os.execvp("ssh", c.command(*sys.argv[2:]))
    else:
        sys.exit(__doc__)
