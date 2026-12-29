#!/usr/bin/env python3
"""lend: what this computer lends to another one of mine, over a connection that only this side opens.

  lend run          keeps it up, and the notes on both sides the same (the agentfest image starts this)
  lend status       is it up, when were the notes last the same, which passwords were asked for
  lend ssh [CMD…]   a shell or one command over there

For as long as it stands, the other one has (borrow.py is its side):
  - passwords, one at a time and by name. Never those listed in the entry lend/never, nor more than so
    many different ones an hour. Every question is written down here.
  - the browsers this computer is signed in with, to drive. Their cookies stay here.
  - the private sites and the services in LEND_SITES and LEND_SERVICES.
Nothing there can open anything here by itself: hanging up ends all of it.

Without LEND_TO there is nobody to lend to; `lend run` then only keeps the copies of the notes, which
the nightly backup takes along.
"""
import collections, fcntl, fnmatch, json, os, re, signal, socket, socketserver, subprocess, sys, threading, time

import notes

HOME = os.path.expanduser("~")
CONFIG = {"neverEntry": "lend/never", "anHour": 30, "every": 15, "browsers": {}}
try:
    with open(f"{HOME}/.config/lend.json") as f:
        CONFIG |= json.load(f)
except FileNotFoundError:
    pass
TO = os.environ.get("LEND_TO", "")  # user@address:port
RUN = os.environ.get("LEND_RUN", f"{HOME}/.cache/lend")  # sockets, and what the other side must not need after a restart
AWAY = os.environ.get("LEND_AWAY", "/home/rounak/.cache/lend")  # the same folder over there
LOG = f"{notes.KEPT}/asked.log"


def log(*words):
    print(time.strftime("%F %T"), *words, flush=True)


# -- passwords -------------------------------------------------------------------------------------

class Lender:
    """Answers one question a connection: a line of JSON, answered by a line of JSON and then the content."""

    def __init__(self):
        self.recent = collections.OrderedDict()  # entry -> when it was first asked for, this hour
        self.lock = threading.Lock()

    @staticmethod
    def store(*args, body=None, timeout=25):
        env = {**os.environ, "PASSWORD_STORE_GPG_OPTS": "--pinentry-mode=error"}  # (locked: say so, don't wait)
        return subprocess.run(["pass", *args], input=body, capture_output=True, timeout=timeout, env=env)

    def never(self):
        """The patterns that stay here. None when they cannot be read: then nothing is lent."""
        got = self.store("show", CONFIG["neverEntry"])
        if got.returncode:
            return None
        return [CONFIG["neverEntry"], *(x.strip() for x in got.stdout.decode().splitlines() if x.strip() and not x.startswith("#"))]

    def refuses(self, name, counts=True):
        """Why this entry stays here, or None."""
        if not re.fullmatch(r"[^\0-\x1f/-][^\0-\x1f]*", name) or ".." in name.split("/"):
            return "that is not the name of an entry"
        patterns = self.never()
        if patterns is None:
            return "home's keyring is locked, or it has no list of what to keep. Run festie-unlock at home"
        low = name.lower()
        if any(fnmatch.fnmatchcase(low, p.lower()) or low.startswith(p.lower().rstrip("/*") + "/") for p in patterns):
            return "home does not lend this one"
        if counts:
            with self.lock:
                now = time.time()
                while self.recent and now - next(iter(self.recent.values())) > 3600:
                    self.recent.popitem(last=False)
                if name not in self.recent and len(self.recent) >= CONFIG["anHour"]:
                    return f"{len(self.recent)} different passwords within an hour: home waits until that has calmed down"
                self.recent.setdefault(name, now)
        return None

    def answer(self, ask, body):
        what, name = ask.get("do"), str(ask.get("name", "")).strip("/")
        if what == "show":
            why = self.refuses(name)
            if why:
                return why, b""
            got = self.store("show", name)
            return (None, got.stdout) if got.returncode == 0 else (got.stderr.decode().strip() or "pass failed", b"")
        if what == "insert":  # a new one; what is there already is changed at home only
            why = self.refuses(name)
            if why or os.path.exists(f"{HOME}/.password-store/{name}.gpg"):
                return why or "there is one already; change it at home", b""
            got = self.store("insert", "-m", name, body=body)
            return (None, b"") if got.returncode == 0 else (got.stderr.decode().strip() or "pass failed", b"")
        if what == "names":
            patterns = self.never()
            if patterns is None:
                return "home's keyring is locked", b""
            top = f"{HOME}/.password-store"
            found = (os.path.relpath(os.path.join(d, f), top)[:-4] for d, _, fs in os.walk(top) for f in fs if f.endswith(".gpg"))
            return None, "\n".join(sorted(n for n in found if not self.refuses_by(patterns, n))).encode()
        return "home does not know that question", b""

    @staticmethod
    def refuses_by(patterns, name):
        low = name.lower()
        return any(fnmatch.fnmatchcase(low, p.lower()) or low.startswith(p.lower().rstrip("/*") + "/") for p in patterns)

    def serve(self, path):
        lender = self

        class Question(socketserver.StreamRequestHandler):
            timeout = 40

            def handle(self):
                try:
                    ask = json.loads(self.rfile.readline(65536))
                    body = self.rfile.read(int(ask.get("bytes", 0)))
                    problem, content = lender.answer(ask, body)
                except Exception as e:  # a broken question must not end the service
                    ask, problem, content = {}, f"{type(e).__name__}", b""
                with open(LOG, "a") as f:
                    f.write(f"{time.strftime('%F %T')} {ask.get('do')} {ask.get('name', '')} {'no: ' + problem if problem else 'given'}\n")
                self.wfile.write(json.dumps({"no": problem} if problem else {"ok": True}).encode() + b"\n" + content)

        listen(path, Question)


# -- browsers --------------------------------------------------------------------------------------

def browser_port(which):
    """Where that browser answers; started if it is not running."""
    b = CONFIG["browsers"][which]
    port_file = os.path.expanduser(b["profile"]) + "/DevToolsActivePort"
    for attempt in range(2):
        try:
            with open(port_file) as f:
                port = int(f.readline())
            with socket.create_connection(("127.0.0.1", port), 3):
                return port
        except (OSError, ValueError):
            if attempt == 0:
                log("starting the browser", which)
                subprocess.run(b["start"], shell=True, capture_output=True, timeout=90)
    raise ConnectionError(f"the browser {which} does not start")


def serve_browser(which, path):
    class Relay(socketserver.BaseRequestHandler):
        def handle(self):
            try:
                there = socket.create_connection(("127.0.0.1", browser_port(which)), 5)
            except Exception as e:
                return log("browser", which, e)
            there.settimeout(None)
            back = threading.Thread(target=pump, args=(there, self.request), daemon=True)
            back.start()
            pump(self.request, there)
            back.join()

    listen(path, Relay)


def pump(source, sink):
    try:
        while data := source.recv(65536):
            sink.sendall(data)
    except OSError:
        pass
    for s in (source, sink):
        try:
            s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 32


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
    return ["-p", port, "-i", os.path.expanduser(os.environ.get("LEND_KEY", "~/.ssh/puffin")), "-S", f"{RUN}/connection",
            "-F", "none", "-o", "IdentitiesOnly=yes", "-o", f"UserKnownHostsFile={known}", "-o", "StrictHostKeyChecking=yes",
            "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3",
            "-o", "LogLevel=ERROR"], user_at


def forwards():
    """What the other side finds, and what each leads to here."""
    out = [(f"{AWAY}/home.sock", f"{RUN}/ask.sock")]
    for i, which in enumerate(sorted(CONFIG["browsers"])):
        out.append((f"127.0.0.1:{9331 + i}", f"{RUN}/browser-{which}.sock"))
    for site in filter(None, os.environ.get("LEND_SITES", "").split(",")):
        address = socket.gethostbyname(site)  # the private door; every private name leads to it
        out.append((f"{address}:443", f"{address}:443"))
    for service in filter(None, os.environ.get("LEND_SERVICES", "").split(",")):
        port, target = service.split("=")
        out.append((f"0.0.0.0:{port}", target))
    return out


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
            out[name] = commit[0] if commit else ""
        return out

    def sync(self, mine):
        there = self.ask("take")
        for name in sorted(set(mine) | set(there)):
            if name not in mine:
                mine[name] = notes.notes(name)
            here = mine[name].take()
            if here and here == there.get(name) == self.same.get(name):
                continue
            url = f"{self.url}{notes.KEPT}/notes/{name}/copy"
            run = lambda *a: subprocess.run(["git", "-C", mine[name].copy, *a], capture_output=True, text=True, env=self.env, timeout=120)
            if there.get(name):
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
            if self.ask("merge", name).get(name) == here:
                self.same[name] = here


def write_status(**what):
    path = f"{notes.KEPT}/status.json"
    try:
        with open(path) as f:
            old = json.load(f)
    except (FileNotFoundError, ValueError):
        old = {}
    with open(f"{path}.new", "w") as f:
        json.dump(old | what, f)
    os.replace(f"{path}.new", path)


def run():
    os.makedirs(RUN, mode=0o700, exist_ok=True)
    os.makedirs(notes.KEPT, exist_ok=True)
    only = open(f"{RUN}/lock", "w")
    fcntl.flock(only, fcntl.LOCK_EX)  # one at a time; the next waits for its turn
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    mine, wait = {n: notes.notes(n) for n in notes.folders()}, 2
    if not TO:
        log("nobody to lend to: only keeping the copies of the notes")
        while True:
            for n in notes.folders():
                mine.setdefault(n, None)
                mine[n] = mine[n] or notes.notes(n)
                mine[n].take()
            write_status(kept=time.time())
            time.sleep(60)
    Lender().serve(f"{RUN}/ask.sock")
    for which in CONFIG["browsers"]:
        serve_browser(which, f"{RUN}/browser-{which}.sock")
    connection = Connection()
    while True:
        p = connection.open()
        if p is None:
            write_status(up=False, trouble=connection.trouble())
            for n in mine.values():  # meanwhile the copies go on
                n.take()
            time.sleep(wait)
            wait = min(wait * 2, 60)
            continue
        log("connected", connection.trouble())
        wait, there = 2, None
        write_status(up=True, since=time.time(), trouble=connection.trouble())
        try:
            there = NotesThere(connection)
            while p.poll() is None:
                there.sync(mine)
                write_status(same=time.time())
                time.sleep(CONFIG["every"])
        except (ConnectionError, OSError, ValueError, subprocess.SubprocessError) as e:
            log("lost:", e)
            write_status(up=False, trouble=str(e))
        finally:
            for q in (there and there.helper, p):
                if q and q.poll() is None:
                    q.terminate()
            time.sleep(wait)


def status():
    try:
        with open(f"{notes.KEPT}/status.json") as f:
            s = json.load(f)
    except FileNotFoundError:
        return print("it has never run here")
    ago = lambda t: f"{int(time.time() - t)} s ago" if time.time() - t < 120 else f"{int((time.time() - t) / 60)} min ago"
    print("up" if s.get("up") else "NOT up", f"since {ago(s['since'])}" if s.get("up") and s.get("since") else "", s.get("trouble") or "")
    if s.get("same"):
        print("notes the same on both sides:", ago(s["same"]))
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
    elif what == "ssh":
        c = Connection()
        os.execvp("ssh", c.command(*sys.argv[2:]))
    else:
        sys.exit(__doc__)
