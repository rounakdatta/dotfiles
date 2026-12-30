#!/usr/bin/env python3
"""lend: what this computer lends to another one of mine, over a connection that only this side opens.

  lend run          keeps it up, and the notes on both sides the same (the agentfest image starts this)
  lend status       is it up, when were the notes last the same, which passwords were asked for
  lend ssh [CMD…]   a shell or one command over there
  lend open         opens its disk, which is locked after every start; `run` does it by itself when it may. If somebody
                    did something to that machine it says what, and `lend open --it-was-me NUMBER` accepts it (disk.py)
  lend now          brings what changed there at once, instead of within the hour, and waits for it (before that machine goes)
  lend spare        what is kept here of the work that exists only there; `lend spare restore DIR` brings it back (spare.py)
  lend personal 8h  lends the browser of that name for so long (30m, 8h, 2d), or takes it back (off)
  lend chrome …     Chrome; with the profile of a browser below it starts so that it may be lent (`lent-chrome`)

For as long as it stands, the other one has (borrow.py is its side):
  - passwords, one at a time and by name. Never those listed in the entry lend/never or lend's own, nor
    more than so many different ones an hour. What was asked is written down here.
  - the browsers this computer is signed in with, to work in web pages (browser.py). Cookies stay here, and
    this computer's network and the sites that open it are closed in them (gate.py). One that is `asked` for
    is lent only after `lend <its name> 8h`; then every site whose password never leaves here is closed too.
  - the accounts that chats run on, but not what it takes to renew them (accounts.py).
  - the private sites, whose address is that of LEND_DOOR, and the services in LEND_SERVICES.
And Paseo here gets to the chats there through the same door (paseo.py).
Nothing there can open anything here by itself: hanging up ends all of it. And nothing comes back from
there but what was asked for, a copy of the work, the notes on work (the others go there and never
return, because the chats here do what their notes say), and what the next machine there will need: what
this one is signed in to, and Paseo's chats (moving.py). A machine that is new gets all of that by itself.

Where the other one is, LEND_TO says, or `door: user@address:port` in the entry of its disk, which counts
more. So a new machine is one changed entry, and nothing here starts again for it.

Without LEND_TO there is nobody to lend to; `lend run` then only keeps the copies of the notes, which
the nightly backup takes along.
"""
import collections, contextlib, fcntl, fnmatch, glob, http.server, io, json, os, re, shlex, shutil, signal, socket, socketserver, subprocess, sys, tempfile, threading, time

import accounts, browser, disk, far, gate, moving, notes, paseo, spare

HOME = os.path.expanduser("~")
CONFIG = {"neverEntry": "lend/never", "disk": "", "anHour": 30, "every": 15, "browsers": {}, "closed": [], "bothWays": ["-work"], "paseo": ""}
try:
    with open(f"{HOME}/.config/lend.json") as f:
        CONFIG |= json.load(f)
except FileNotFoundError:
    pass
TO = os.environ.get("LEND_TO", "")  # user@address:port
RUN = os.environ.get("LEND_RUN", f"{HOME}/.cache/lend")  # sockets, and what the other side must not need after a restart
AWAY = os.environ.get("LEND_AWAY", "/home/rounak/.cache/lend")  # the same folder over there
AWAY_KEPT = os.environ.get("LEND_AWAY_KEPT", "/home/rounak/.local/share/lend")  # and there, the notes' copies
LOG = f"{notes.KEPT}/asked.log"
LARGEST = 1 << 20  # bytes of an entry
LOCKED = "home's passwords are locked. Run festie-unlock at home"


def plain(said):
    """The other side's words too are only words on my screen."""
    return re.sub(r"[^ -~\n]", "?", str(said))


def log(*words):
    print(time.strftime("%F %T"), plain(" ".join(map(str, words))).replace("\n", "; ")[:500], flush=True)


def read(path, nothing):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return nothing


def write(path, what):
    """In one move: nobody reads half of it."""
    with open(f"{path}.new", "w") as f:
        json.dump(what, f)
    os.replace(f"{path}.new", path)


def made_of():
    """Which configuration and which version of me this is."""
    return [os.path.realpath(x) for x in (f"{HOME}/.config/lend.json", shutil.which("lend") or __file__)]


# -- passwords -------------------------------------------------------------------------------------

class Lender:
    """Answers one question a connection: a line of JSON, answered by a line of JSON and then the content."""

    top = os.path.realpath(f"{HOME}/.password-store")

    def __init__(self):
        self.recent = collections.OrderedDict(read(f"{RUN}/recent", {}))  # entry -> when it was first asked for, this hour (a new start is no new hour)
        self.patterns = None, []  # which list of what stays was read last, and what it says
        self.written = {}  # question and answer -> when it was written down, this hour
        self.counting, self.adding, self.writing = threading.Lock(), threading.Lock(), threading.Lock()
        self.at_once = threading.BoundedSemaphore(3)  # so that no number of questions keeps this computer busy

    @staticmethod
    def store(*args, body=None):
        env = {**os.environ, "PASSWORD_STORE_GPG_OPTS": "--pinentry-mode=error"}  # (locked: say so, don't wait)
        return subprocess.run(["pass", *args], input=body, capture_output=True, timeout=25, env=env)

    def never(self):
        """The patterns that stay here. Unless they can be read, nothing is lent."""
        looks = notes.stamp(f"{self.top}/{CONFIG['neverEntry']}.gpg")
        if looks and self.patterns[0] == looks:
            return self.patterns[1]
        got = self.store("show", CONFIG["neverEntry"])
        if got.returncode:
            raise PermissionError(LOCKED if looks else "home's list of the passwords to keep is gone")
        lines = [x.strip() for x in got.stdout.decode().splitlines()]
        self.patterns = looks, [os.path.dirname(CONFIG["neverEntry"]), CONFIG["disk"] or "-", *(x for x in lines if x and x[0] != "#")]
        return self.patterns[1]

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
        if not name or name != os.path.normpath(name) or len(name) > 200 or name[0] in "-/" or any(ord(c) < 32 for c in name) \
                or not path.startswith(self.top + "/") or "/." in f"/{name}{path[len(self.top):]}":  # (.git is in there too)
            raise PermissionError("that is not the name of an entry")
        patterns = self.never()
        if self.kept(patterns, name) or self.kept(patterns, os.path.relpath(path, self.top)[:-4]):
            raise PermissionError("home does not lend this one")
        return path

    def count(self, path):
        now = time.time()
        with self.counting:
            while self.recent and now - next(iter(self.recent.values())) > 3600:
                self.recent.popitem(last=False)
            if path not in self.recent:
                if len(self.recent) >= CONFIG["anHour"]:
                    raise PermissionError(f"{len(self.recent)} different passwords within an hour. Home waits until that has calmed down")
                self.recent[path] = now
                write(f"{RUN}/recent", self.recent)

    def answer(self, ask, body):
        what, name = str(ask["do"]), str(ask.get("name", "")).strip("/")
        if what == "names":
            patterns = self.never()
            return "\n".join(sorted(n for n in self.names() if not self.kept(patterns, n))).encode()
        if what == "push":  # to where this store always goes (`pass git push` itself ends well even if it did not work)
            got = subprocess.run(["git", "-C", self.top, "push"], stdin=subprocess.DEVNULL, capture_output=True, timeout=40, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
            if got.returncode:
                raise PermissionError(f"home could not push its store ({plain(got.stderr.decode(errors='replace')).strip()[-150:]}). Put it in order at home")
            return b""
        if what not in ("show", "insert"):
            raise PermissionError("home does not know that question")
        path = self.entry(name)
        if what == "show" and not os.path.isfile(path):
            raise PermissionError("it is not in the password store")
        with self.adding if what == "insert" else contextlib.nullcontext():
            if what == "insert" and os.path.exists(path):  # what is there already is changed at home only
                raise PermissionError("there is one already. Change it at home")
            self.count(path)
            got = self.store("show", name) if what == "show" else self.store("insert", "-m", name, body=body)
        if got.returncode:
            raise PermissionError(LOCKED if b"decryption failed" in got.stderr else got.stderr.decode(errors="replace").strip().split("\n")[-1] or "pass failed")
        return got.stdout if what == "show" else b""

    def write_down(self, asked, problem):
        """Each question with its answer once an hour, so that no number of them fills this disk or hides another."""
        now = time.time()
        with self.writing:
            self.written = {x: when for x, when in self.written.items() if now - when < 3600}
            if (asked, problem) not in self.written and (not problem or len(self.written) < 200):
                with open(LOG, "a") as f:
                    f.write(f"{time.strftime('%F %T')} {asked} {'no: ' + problem if problem else 'given'}\n".encode("ascii", "backslashreplace").decode())
                self.written[asked, problem] = now

    def serve(self, path):
        lender = self

        class Question(socketserver.StreamRequestHandler):
            timeout = 40

            def handle(self):
                asked, problem, content = "", None, b""
                try:
                    ask = json.loads(self.rfile.readline(65536))
                    asked = re.sub(r"[\0-\x1f]", "?", f"{ask['do']} {str(ask.get('name', '')).strip('/')}")[:300]
                    size = max(0, int(ask.get("bytes", 0)))
                    if size > LARGEST:
                        raise PermissionError("too large for an entry")
                    if len(body := self.rfile.read(size)) < size:
                        raise PermissionError("it did not arrive as a whole, so home keeps nothing of it")
                    with lender.at_once:
                        content = lender.answer(ask, body)
                except PermissionError as e:
                    problem = str(e)
                except Exception as e:  # a broken question must not end the service
                    problem = f"home did not understand ({type(e).__name__})"
                try:
                    lender.write_down(asked, problem)
                except OSError as e:
                    problem, content = f"home can't write down what it gives ({e.strerror})", b""
                with contextlib.suppress(OSError):  # (it may have hung up)
                    self.wfile.write(json.dumps({"no": problem} if problem else {"ok": True, "bytes": len(content)}).encode() + b"\n" + content)

        listen(path, Question)


# -- browsers --------------------------------------------------------------------------------------

def door():
    """The private sites' address; every private name leads to it."""
    return socket.gethostbyname(os.environ["LEND_DOOR"]) if os.environ.get("LEND_DOOR") else ""


def lent(which):
    """Until when, and which sites are closed in it."""
    if not CONFIG["browsers"][which].get("asked"):
        return float("inf"), CONFIG["closed"]
    until, sites = read(f"{RUN}/lent-{which}", (0, []))
    return until, sorted({*sites, *CONFIG["closed"]})


def way_out(which):
    """The address of the gate of this browser (gate.py)."""
    return "127.9.9.9", 9321 + sorted(CONFIG["browsers"]).index(which)


def profile_of(which):
    return os.path.expanduser(CONFIG["browsers"][which]["profile"])


def opened_more(which, sites):
    """Could it have a page of one of these from before that was closed?"""
    return bool(set(sites) - set(read(f"{RUN}/walls-{which}", [])))


def lend_browser(which, how_long):
    """From now on, for so long. It starts anew if it runs without walls, or could have a page of what is closed from now on."""
    said = re.fullmatch(r"(\d+)([mhd])", how_long)
    if not CONFIG["browsers"][which].get("asked") or not said and how_long != "off":
        sys.exit(__doc__)
    until = time.time() + int(said[1]) * {"m": 60, "h": 3600, "d": 86400}[said[2]] if said else 0
    sites = sorted({*CONFIG["closed"], *Lender().sites()}) if until else []
    os.makedirs(RUN, mode=0o700, exist_ok=True)
    write(f"{RUN}/lent-{which}", [until, sites])
    if browser.walls(profile_of(which)) != (browser.flags(way_out(which)) if until else []) or opened_more(which, sites):
        browser.close(profile_of(which))
    print(how_it_is_lent(which))


def how_it_is_lent(which):
    until = lent(which)[0]
    return f"{which}: " + ("always" if until == float("inf") else f"until {time.strftime('%a %H:%M', time.localtime(until))}" if until > time.time() else f"no. `lend {which} 8h` lends it for 8 hours")


def start_chrome(args):
    """In place of this process. Any other profile starts as always, and so does a browser that is not lent now, or has no gate."""
    for which in CONFIG["browsers"] if TO else ():
        profile, (until, sites) = profile_of(which), lent(which)
        if f"--user-data-dir={profile}" in args and until > time.time() and gate.up(way_out(which)):
            args = [*browser.flags(way_out(which)), *args]
            if not browser.process(profile)[0]:  # What a closed site left there would show without asking it. (Its sign-ins stay.)
                for kept in ("Service Worker", "Cache", "Code Cache"):
                    for folder in glob.glob(f"{glob.escape(profile)}/*/{kept}"):
                        shutil.rmtree(folder, ignore_errors=True)
                write(f"{RUN}/walls-{which}", sites)
    os.execvp("google-chrome-stable", ["google-chrome-stable", *args])


def serve_browser(which, path, connection):
    b, tabs, starting, here = CONFIG["browsers"][which], browser.Tabs(f"{RUN}/tabs-{which}"), threading.Lock(), set()
    profile, flags, say = profile_of(which), browser.flags(way_out(which)), lambda x: log(f"browser {which}:", x)

    if tabs.used and browser.walls(profile):  # Chrome doesn't say what it is saving to somebody who comes later, so nobody would see to that
        say("it has tabs of theirs from before I started, so it starts anew")
        tend(lambda: browser.close(profile))
        tabs.forget()

    def closed():
        until, sites = lent(which)
        if time.time() > until:
            raise PermissionError(f"home lends this browser only when Rounak says so there, in any chat: `lend {which} 8h`")
        return sites

    def started():
        """Its port. It starts if it does not run, and starts anew if it may have what is closed by now."""
        if browser.walls(profile) and opened_more(which, closed()):
            log("more is closed now, so it starts anew:", which)
            browser.close(profile)
        if port := browser.running(profile, flags):
            return port
        log("starting the browser", which)
        done = subprocess.run(b["start"], shell=True, capture_output=True, timeout=90)
        try:
            if port := browser.running(profile, flags):
                return port
            log("it does not start:", done.stderr.decode(errors="replace")[-300:])
        except PermissionError as e:
            log("what starts it does not go through lent-chrome:", b["start"], e)
        raise ConnectionError("home can't start it as one that may be lent. Its log says why (kubectl logs)")

    class Relay(socketserver.BaseRequestHandler):
        def handle(self):
            one = None
            try:
                sites = closed()
                if not browser.room():
                    raise PermissionError("home's disk is nearly full")
                with starting:
                    port = started()
                one = browser.Borrowed(self.request, port, tabs, connection.bring, connection.send, say, sites)
                here.add(one)
                one.serve()
            except Exception as e:
                say(e)
                with contextlib.suppress(OSError):
                    self.request.settimeout(5)
                    if not one:
                        self.request.recv(65536)  # (left unread, it would cut the answer off)
                    self.request.sendall(f"HTTP/1.1 503 Not lent\r\nConnection: close\r\n\r\n{e}\n".encode(errors="replace"))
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
                    if not browser.room():
                        say("home's disk is nearly full, so their tabs are closed")
                    tabs.files(port, connection.send, say)  # (somebody has to see to what they save)
                    tabs.tidy(port)
                elif tabs.used:
                    tabs.forget()  # (that browser is gone, and they with it)
            except Exception as e:  # (whatever it is, the next round is due)
                say(f"{type(e).__name__} {e}")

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

def where():
    """user@address:port of the other computer. While the passwords are locked, it is where it was last."""
    path, said = f"{notes.KEPT}/door.json", ""
    if CONFIG["disk"]:
        with contextlib.suppress(disk.Closed, OSError, subprocess.SubprocessError):
            said = the_disk().facts()[1].get("door", "") or "-"
            if said != read(path, ""):
                write(path, said)
    said = said or read(path, "")
    return said if re.fullmatch(r"[\w.-]+@[\w.-]+:\d+", said) else TO


def ssh_options():
    user_at, port = where().rsplit(":", 1)
    address = user_at.split("@")[-1]
    known = f"{RUN}/known_hosts"
    with open(f"{known}.{os.getpid()}", "w") as f:
        f.write(f"[{address}]:{port} {os.environ['LEND_HOST_KEY']}\n")
    os.replace(f"{known}.{os.getpid()}", known)
    key = os.path.expanduser(os.environ.get("LEND_KEY", "~/.ssh/lend"))
    if CONFIG["paseo"]:  # (~/.ssh/config includes it. What Paseo needs of the options below, for a connection of its own)
        with open(f"{RUN}/ssh_config.{os.getpid()}", "w") as f:
            f.write("\n  ".join((f"Host {paseo.door(CONFIG['paseo'])}", f"HostName {address}", f"Port {port}", f"User {user_at.split('@')[0]}", f'IdentityFile "{key}"', "IdentitiesOnly yes", f'UserKnownHostsFile "{known}"',
                                "StrictHostKeyChecking yes", "ServerAliveInterval 10", "ServerAliveCountMax 3")) + "\n")
        os.replace(f"{RUN}/ssh_config.{os.getpid()}", f"{RUN}/ssh_config")
    return ["-p", port, "-i", key, "-S", f"{RUN}/connection",
            "-F", "none", "-o", "IdentitiesOnly=yes", "-o", f"UserKnownHostsFile={known}", "-o", "StrictHostKeyChecking=yes",
            "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3",
            "-o", "LogLevel=ERROR"], user_at


def forwards():
    """What the other side finds, and what each leads to here."""
    out = [(f"{AWAY}/home.sock", f"{RUN}/ask.sock")]
    out += [(f"127.0.0.1:{port}", f"{RUN}/browser-{which}.sock") for which, port in browser_ports().items()]
    if address := door():
        out.append((f"{address}:443", f"{address}:443"))
    out += [tuple(service.split("=")) for service in os.environ.get("LEND_SERVICES", "").split()]
    return out


def browser_ports():
    return {which: 9331 + i for i, which in enumerate(sorted(CONFIG["browsers"]))}


# (there: what comes in as a file of $6 bytes, in $1 as $2; with $5 as $3 ($4 is its ending) and a number, if there is one of that name. It has that name once it is whole)
SAVE = '''mkdir -p "$1" && cd "$1" || exit 1; n=$2; i=0; t=.lent-$$
trap 'rm -f "$t"' EXIT; trap 'exit 1' HUP INT PIPE TERM
cat > "$t" || exit 1
[ "$(stat -c %s "$t")" = "$6" ] || { echo "only a part of it came" >&2; exit 1; }
[ -z "$5" ] || until (set -C; : > "$n") 2> /dev/null; do i=$((i + 1)); [ $i -lt 1000 ] || exit 1; n="$3 ($i)$4"; done
mv -fT -- "$t" "$n" && printf %s "$PWD/$n"'''


class Connection:
    def __init__(self):
        self.options, self.to = ssh_options()
        self.p, self.missing, self.trouble = None, [], ""
        self.stood = None  # the last one that came up
        self.began, self.known = 0, None  # when it came up; the connection over which we saw that its machine is not a new one, or no longer
        self.new = False  # its machine was one, and its work has not been asked about since

    def up(self):
        return bool(self.p) and self.p.poll() is None

    def stands(self):
        """It is up, and not only dialling."""
        return self.up() and self.stood is self.p

    def says(self, *what):
        return subprocess.run(["ssh", *self.options, *what, self.to], capture_output=True, text=True, errors="replace", timeout=40)

    def open(self):
        """Dials. Is the other side there?"""
        self.says("-O", "exit")
        self.options, self.to = ssh_options()
        with contextlib.suppress(FileNotFoundError):  # (one that was killed left it, and no later one would get past it)
            os.remove(f"{RUN}/connection")
        self.missing = forwards()
        with contextlib.suppress(FileNotFoundError):
            os.remove(f"{RUN}/ssh.log")
        with open(f"{RUN}/ssh.log", "a") as said:
            self.p = subprocess.Popen(["ssh", "-N", "-M", *self.options, self.to], stdin=subprocess.DEVNULL, stdout=said, stderr=said)
        end = time.time() + 20
        while self.up() and time.time() < end:
            if self.says("-O", "check").returncode == 0:
                self.began, self.stood = time.time(), self.p
                return True
            time.sleep(.25)
        self.p.kill()
        with open(f"{RUN}/ssh.log", errors="replace") as said:
            self.trouble = said.read(2000).strip() or "no answer"
        return False

    def lends(self):
        """Puts up there what is not there yet. (A port may be held by the connection before this one, for half a minute.)"""
        if os.path.getsize(f"{RUN}/ssh.log") > 1 << 20:  # (a line for each time that something here does not answer them)
            os.truncate(f"{RUN}/ssh.log", 0)
        for there, here in list(self.missing):
            done = self.says("-O", "forward", "-R", f"{there}:{here}")
            if done.returncode:
                self.trouble = f"{there} is not lent yet: {done.stderr.strip()[-200:]}"
            else:
                self.missing.remove((there, here))
        self.trouble = self.trouble if self.missing else ""

    def command(self, *args):
        return ["ssh", *self.options, "-o", "ControlMaster=no", self.to, *args]

    def receive(self, command, f, most, timeout=None, given=b""):
        return far.hear(self.command(command), f, most, timeout or 300 + most // 50_000, given)  # (a slow line is slow, not broken)

    def bring(self, there, here, most=300 << 20):
        with open(here, "wb") as f:
            if self.receive(f"cat -- {shlex.quote(there)}", f, most, 900) == most:
                raise ConnectionError("too large")

    def send(self, here, there, free=False):
        """`free`: under a name that nothing has there yet. Returns where it is."""
        (folder, name), out = os.path.split(there), io.BytesIO()
        with open(here, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            self.receive(shlex.join(["sh", "-c", SAVE, "sh", folder, name, *os.path.splitext(name), "yes" if free else "", str(size)]), out, 4096, 300 + size // 50_000, f)
        return out.getvalue().decode(errors="replace")

    def tell(self):
        """The other side's list of the browsers it can use: profile folder, port."""
        lines = "".join(f"{os.path.basename(CONFIG['browsers'][w]['profile'])} {port}\n" for w, port in browser_ports().items())
        self.receive(f"cat > {AWAY}/browsers", io.BytesIO(), 1, 30, lines.encode())


class NotesThere:
    """The other side's half of the notes, for as long as this connection stands."""

    def __init__(self, connection):
        self.connection = connection
        self.helper = subprocess.Popen(connection.command("lend-notes"), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.said = far.tail(self.helper.stderr)
        self.same = {}  # folder -> the commit both had
        self.checked = {}  # folder -> when both looked whether what they keep is damaged
        self.url = f"ssh://{connection.to}:{TO.rsplit(':', 1)[1]}"
        self.env = {**notes.ENV, "GIT_SSH_COMMAND": shlex.join(["ssh", *connection.options, "-o", "ControlMaster=no"])}

    def end(self):
        self.helper.kill()
        with contextlib.suppress(BrokenPipeError):
            self.helper.stdin.close()
        self.helper.wait()

    def ask(self, *words):
        """Its folders and their newest commits, and in self.wrong what it could not do."""
        timer, out, self.wrong = threading.Timer(300, self.helper.kill), {}, []
        timer.daemon = True
        timer.start()
        try:
            self.helper.stdin.write(" ".join(words).encode() + b"\n")
            self.helper.stdin.flush()
            while (line := self.helper.stdout.readline(1000)) != b".\n":
                if not line.endswith(b"\n") or len(out) + len(self.wrong) > 1000:
                    raise ConnectionError(f"the other side's notes helper is gone. {self.said()}")
                name, _, rest = line.decode(errors="replace").strip().partition(" ")
                if name == "!":
                    self.wrong.append(f"there: {rest}")
                elif not re.fullmatch(r"[\w-][\w.-]*", name) or not re.fullmatch(r"[0-9a-f]*", rest):  # (it is theirs, and could lead to other notes here)
                    raise ConnectionError(f"not a folder of notes: {line!r:.100}")
                else:
                    out[name] = rest
        except BrokenPipeError:
            raise ConnectionError(f"the other side's notes helper is gone. {self.said()}") from None
        finally:
            timer.cancel()
        return out

    def sync(self, mine):
        """One round. Returns what could not be made the same."""
        there = self.ask("take")
        wrong, root = self.wrong, HOME.replace("/", "-")
        for name in sorted(set(mine) | set(there)):
            both = any(name == root + x or name.startswith(root + x + "-") for x in CONFIG["bothWays"])
            if name not in mine and not both:
                continue
            try:
                if name not in mine:
                    mine[name] = notes.notes(name)
                wrong += self.one(name, mine[name], there.get(name), both)
            except ConnectionError:
                raise
            except (OSError, ValueError) as e:
                wrong.append(f"{name}: {e}")
                if name in mine and time.time() - self.checked.get(name, 0) > 3600:  # (one that is damaged begins anew)
                    self.checked[name] = time.time()
                    mine[name].check(), self.ask("check", name)
                    wrong += [f"{name}: {x}" for x in mine[name].wrong] + self.wrong
        return list(dict.fromkeys(wrong))

    def one(self, name, mine, there, both):
        here = mine.take()
        wrong = [f"{name}: {x}" for x in mine.wrong]
        if here and here == self.same.get(name) and (not both or here == there):
            return wrong
        # (What the other side has may be anything, so no file that git makes of it gets larger than 128 MB.)
        git = lambda *a, f=None, most=4096: far.hear(["sh", "-c", 'ulimit -f 262144; exec "$@"', "sh", "git", "-C", mine.copy, *a], f or io.BytesIO(), most, 120, env=self.env)
        url = f"{self.url}{AWAY_KEPT}/notes/{name}/copy"
        if both and there:
            git("fetch", "-q", "--no-tags", url, "+refs/heads/main:refs/remotes/away")
            sizes = io.BytesIO()
            if git("ls-tree", "-r", "--format=%(objectsize)", "refs/remotes/away", f=sizes, most=1 << 16) == 1 << 16 or sum(int(x) for x in sizes.getvalue().split() if x.isdigit()) > 64 << 20:
                raise ValueError("what the other side has there is too much for notes, so it stays there")
            here = mine.merge("refs/remotes/away")
            wrong = [f"{name}: {x}" for x in mine.wrong]
        if not here:
            return wrong
        if not there:
            self.ask("take", name)  # makes the folder
        git("push", "-q", url, "+refs/heads/main:refs/heads/from-home")
        got = self.ask("merge", name).get(name)
        wrong += self.wrong
        if not wrong and (got == here or not both):
            self.same[name] = here
        return wrong


STATUS = f"{notes.KEPT}/status.json"


def write_status(one_at_a_time=threading.Lock(), **what):
    with one_at_a_time, contextlib.suppress(OSError):  # (on a full disk the rest must go on)
        write(STATUS, read(STATUS, {}) | what)


class How(http.server.BaseHTTPRequestHandler):
    """For the monitoring, which tells me: when the notes were last the same on both sides, when all
    of the work there was last copied, and how much others did to the other computer (disk.py)."""

    def do_GET(self):
        s, its_disk = read(STATUS, {}), the_disk()
        said = json.dumps({"same": s.get("same"), "spared": s.get("whole"), "others": its_disk.unsure() if its_disk else 0}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(said)))
        self.end_headers()
        self.wfile.write(said)

    log_message = lambda *_: None


def at_once(what):
    """Did `lend now` ask for it?"""
    with contextlib.suppress(FileNotFoundError):
        os.remove(f"{RUN}/now-{what}")
        return True
    return False


def now():
    """All that changed there comes here now. What could not come, or None."""
    start = time.time()
    if not runs() or not read(STATUS, {}).get("up"):
        return "not connected"
    for what in ("moving", "spare"):
        open(f"{RUN}/now-{what}", "w").close()
    while time.time() - start < 3600:
        time.sleep(1)
        s = read(STATUS, {})
        if not s.get("up"):
            return "it hung up"
        if s.get("unmoved") and time.time() - start > 60:
            return s["unmoved"]
        if min(s.get("moving", 0), s.get("spared", 0)) > start:
            return "\n  ".join(x for x in s.get("spare", []) if "NOT" in x) or None
    return "not in an hour"


def keep_spare(connection):
    """Once an hour a copy of the work that exists only there. If it fails, again after ten minutes or over the next connection."""
    copy, failed, last = spare.Spare(connection.receive), (None, 0), 0  # (in mind as well: this disk may be too full to write it down)
    owed = None, 0
    while True:
        time.sleep(min(5, CONFIG["every"]))
        p = connection.p
        if not connection.up() or connection.known is not p:
            continue
        if connection.new:
            connection.new, last = False, 0
        if at_once("spare"):
            last, failed = 0, (None, 0)
            write_status(spared=0)
        if time.time() - owed[1] > 60 or owed[0] is not p:  # (a new machine gets the work of the one before it)
            owed = p, time.time()
            if (said := tend(copy.give_back)) is not None:
                log(said)
                write_status(back=said)
        if time.time() - max(last, read(STATUS, {}).get("spared", 0)) < 3600 or failed[0] is p and time.time() - failed[1] < 600:
            continue
        try:
            files, last = copy.fetch(), time.time()
            write_status(spared=time.time(), spare=[f"{files} files came, {copy.came / 1e6:.1f} MB", *(f"NOT copied: {x}" for x in copy.trouble)])
            if not copy.trouble:
                write_status(whole=time.time())
        except Exception as e:  # (what it says is theirs, so it can be anything)
            write_status(spare=[f"{type(e).__name__}: {e}"])
            failed = p, time.time()


def keep_moving(connection):
    """Every five minutes what the next machine there needs. And this one, if it is new, gets what the last one had."""
    what, last = moving.Moving(connection.receive), 0
    while True:
        time.sleep(min(5, CONFIG["every"]))
        p = connection.p
        if not connection.up() or connection.known is p and time.time() - last < 300 and not at_once("moving"):
            continue
        try:
            if connection.known is not p and what.arrive():
                log("a new machine there: it is signed in like the one before it, and starts anew")
                connection.new = True
                write_status(spared=0, back="")
                time.sleep(min(10, CONFIG["every"]))  # (it hangs up)
                continue
            connection.known = p
            last = time.time()
            if not spare.room():
                raise ConnectionError("this disk is nearly full, so nothing comes over")
            what.keep()
            write_status(moving=time.time(), unmoved="")
        except Exception as e:
            write_status(unmoved=f"{type(e).__name__}: {e}")
            if time.time() - connection.began > 120:  # (the copy of the work does not wait for ever)
                connection.known = p


def keep_accounts(connection):
    """Those that chats run on here are there too, within a minute of any change."""
    lent = accounts.Accounts(connection.receive)
    while True:
        time.sleep(CONFIG["every"])
        p = connection.p
        if not connection.up() or connection.known is not p:
            continue
        try:
            if done := lent.round(p):
                log("accounts there:", *done)
            write_status(accounts=lent.trouble)
        except Exception as e:
            write_status(accounts=[f"{type(e).__name__}: {e}"])
            time.sleep(4 * CONFIG["every"])


def keep_paseo(connection):
    """Paseo here takes the short way to the one there, whenever there is one."""
    way, last = way_of_paseo(), None
    while way:
        time.sleep(CONFIG["every"])
        said = tend(lambda: way.round(connection.stands()))
        if said and said != last:
            log("Paseo:", said)
        last = said or last


def way_of_paseo():
    return paseo.Way(CONFIG["paseo"], f"{notes.KEPT}/paseo-relay", f"{RUN}/ssh_config") if CONFIG["paseo"] else None


def tend(what):
    """Does it, or says why not. What is around it goes on."""
    try:
        return what()
    except Exception as e:
        return str(e) if isinstance(e, (disk.Closed, ConnectionError)) else f"{type(e).__name__}: {e}"


def run():
    os.makedirs(RUN, mode=0o700, exist_ok=True)
    os.makedirs(notes.KEPT, exist_ok=True)
    only = open(f"{RUN}/lock", "w")
    fcntl.flock(only, fcntl.LOCK_EX)  # one at a time; the next waits for its turn
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    tempfile.tempdir = f"{RUN}/files"  # (what passes through. One that was killed leaves it here)
    shutil.rmtree(tempfile.tempdir, ignore_errors=True), os.makedirs(tempfile.tempdir, exist_ok=True)
    began, mine, wait, looked = made_of(), {}, 2, 0

    def round_():
        if made_of() != began:
            log("there is another version or configuration of me by now, so I start anew")
            sys.exit(0)
        for n in notes.folders():
            if n not in mine:
                mine[n] = notes.notes(n)

    def copies():
        """Home's own notes go into their copies, whatever else is going on."""
        round_()
        wrong = [f"{name}: {x}" for name, n in mine.items() if n.take() is not None for x in n.wrong]
        write_status(kept=time.time(), wrong=wrong)

    def look():
        """The log of the other computer's provider, once an hour, whether or not that computer answers."""
        nonlocal looked
        if its_disk and time.time() - looked > 3600:
            looked = time.time()
            write_status(log=tend(lambda: its_disk.look() and None))

    if not TO:
        log("nobody to lend to: only keeping the copies of the notes")
        while True:
            if said := tend(copies):
                log(said)
            time.sleep(60)
    connection, its_disk = Connection(), the_disk()
    Lender().serve(f"{RUN}/ask.sock")
    if port := os.environ.get("LEND_STATUS_PORT"):
        threading.Thread(target=http.server.ThreadingHTTPServer(("", int(port)), How).serve_forever, daemon=True).start()
    for which in CONFIG["browsers"]:
        serve_browser(which, f"{RUN}/browser-{which}.sock", connection)
    for keeper in (keep_accounts, keep_moving, keep_spare, keep_paseo):
        threading.Thread(target=keeper, args=(connection,), daemon=True).start()
    while True:
        there, since = None, 0
        try:
            if connection.open():
                since, untold = time.time(), True
                log("connected")
                write_status(up=True, since=since, disk="open", **({} if read(STATUS, {}).get("at") == connection.to else {"at": connection.to, "back": ""}))
                while connection.up():
                    connection.lends()
                    untold = untold and tend(connection.tell)
                    write_status(trouble=connection.trouble or untold or "")
                    if spare.room():
                        round_()
                        try:
                            there = there or NotesThere(connection)
                            wrong = there.sync(mine)
                        except ConnectionError as e:  # its helper is gone, which is no reason to take the passwords away
                            there.end()
                            wrong, there = [f"there: {e}"], None
                        write_status(kept=time.time(), wrong=wrong, **({} if wrong else {"same": time.time()}))
                    else:  # nothing comes in, but what is here is kept
                        copies()
                    look()
                    time.sleep(CONFIG["every"])
                connection.trouble = "it hung up"
        except Exception as e:
            connection.trouble = f"{type(e).__name__}: {e}"
        finally:
            if there:
                there.end()
            if connection.up():
                connection.p.terminate()
        if since:
            log("lost:", connection.trouble)
        write_status(up=False, trouble=connection.trouble, **({} if since or not its_disk else {"disk": tend(its_disk.open)}))
        if said := tend(copies):
            log(said)
        look()
        wait = 2 if since and time.time() - since > 60 else min(wait * 2, 60)
        time.sleep(wait)


def the_disk():
    return disk.Disk(CONFIG["disk"], Lender.store, notes.KEPT, RUN) if CONFIG["disk"] else None


def runs():
    """Is `lend run` at it?"""
    try:
        with open(f"{RUN}/lock") as f:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        pass
    return False


def status():
    s, its_disk = read(STATUS, {}), the_disk()
    say = lambda *words, sep=" ": print(plain(sep.join(map(str, words))))
    if not s:
        return say("it has never run here")
    ago = lambda t: "never" if not t else f"{int(time.time() - t)} s ago" if time.time() - t < 120 else f"{int((time.time() - t) / 60)} min ago"
    if not runs():
        say("NOT running, so nothing is lent and no note goes over. (`lend run`; in the agentfest image it starts again by itself.) What was last:")
    say("up" if s.get("up") else "NOT up", f"since {ago(s['since'])}, to {s.get('at')}" if s.get("up") and s.get("since") else "", s.get("trouble") or "")
    if not spare.room():
        say("THIS disk is nearly full, so nothing comes over from there")
    if its_disk:
        say("its disk:", s.get("disk"), s.get("log") or "", its_disk.others())
    say("browsers lent:", *map(how_it_is_lent, sorted(CONFIG["browsers"])), sep="\n  ")
    say("accounts for chats the same there:", ", ".join([*accounts.seats(), *("ChatGPT" for x in (f"{HOME}/.codex/auth.json",) if accounts.lent_plan(x))]) or "none", *(f"\n  NOT {x}" for x in s.get("accounts", [])))
    if way := way_of_paseo():
        say("Paseo gets there", way.now())
    say("notes the same on both sides:", ago(s.get("same")), *(f"\n  NOT {x}" for x in s.get("wrong", [])[:20]))
    say("a copy of the work there:", ago(s.get("spared")), *(f"\n  {x}" for x in s.get("spare", [])))
    say("what the next machine there will need, sign-ins and chats:", ago(s.get("moving")), f"\n  NOT now: {s['unmoved']}" if s.get("unmoved") else "")
    if s.get("back"):
        say(s["back"])
    with contextlib.suppress(FileNotFoundError), open(LOG) as f:
        today = [x for x in f if x.startswith(time.strftime("%F"))]
        say("passwords asked for today:", len(today), *(f"\n  {x.strip()}" for x in today[-5:]))


if __name__ == "__main__":
    what, more = (sys.argv + ["status"])[1], sys.argv[2:]
    if what == "run":
        run()
    elif what == "status":
        status()
    elif what == "chrome":
        start_chrome(more)
    elif what in CONFIG["browsers"] and len(more) == 1:
        try:
            lend_browser(what, more[0])
        except (PermissionError, ConnectionError) as e:
            sys.exit(str(e))
    elif what == "open" and (not more or more[0] == "--it-was-me" and more[1:] and more[1].isdigit()):
        os.makedirs(RUN, mode=0o700, exist_ok=True)
        its_disk = the_disk() or sys.exit("this computer has no key of another one's disk")
        print(plain(tend(lambda: its_disk.open(*map(int, more[1:]))) + its_disk.others()))
    elif what == "now" and not more:
        said = now()
        sys.exit(plain(f"NOT all of it: {said}") if said else print("all that changed there is here"))
    elif what == "spare" and not more:
        spare.show()
    elif what == "spare" and more[0] == "restore" and len(more) in (2, 3):
        sys.exit(1 if spare.restore(*map(os.path.abspath, more[1:])) else 0)
    elif what == "ssh" and TO:
        os.execvp("ssh", Connection().command(*more))
    else:
        sys.exit(__doc__)
