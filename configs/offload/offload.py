#!/usr/bin/env python3
"""Run a heavy command on the machine with the most room, as if it ran here.

  offload npm test                          in this folder; what it changes comes back
  offload 'npm ci && npm test | tail -40'   quote anything with && | > ; or *
  offload - <<'END'                         or give a longer script this way
  offload --port 5173 npm run dev           its port 5173 answers here too, on 127.0.0.1
  offload --with ~/personal/lib npm test    send one more folder, file or variable (repeatable)
  offload --on NAME npm test                on that machine only ("here" is this one)
  offload --status                          the machines, and what runs on them

It sends the git repository you are in (or this folder) and whatever the command names, runs the
command at the same path on another machine, shows its output as it comes, brings back the files it
changed, and exits with its code. A background process ends with the command. When no other machine
answers, or the command needs something that must not leave this one, it runs here. When all are
full it waits its turn.

These never leave: dot-folders of the home, the folders in keepHere (~/.config/offload.json), and
files and variables that look like secrets, unless --with names them.
"""
import ctypes, fcntl, fnmatch, glob, hashlib, json, os, re, select, shlex, shutil, signal, socket, stat, subprocess, sys, termios, threading, time, uuid
from contextlib import ExitStack, contextmanager, suppress
from functools import cache
from urllib.parse import quote, unquote

HOME = os.path.expanduser("~")
STATE = f"{HOME}/.cache/offload"
CONFIG = f"{HOME}/.config/offload.json"
SPARE_MB = 2048  # a job starts only where this much memory is free
PATIENCE = 1200  # seconds to wait for a turn before giving up
KEEP_DAYS = 3  # how long a machine keeps a copy nobody uses
TOO_BIG, LARGE = 3 << 30, 300 << 20  # bytes: more never goes; more goes only as far as the command names it
BUSY, LOST = 75, 76  # exit codes of our own: no room in time; the other machine, or whoever asked, went away

# Folders a tool can always make again. One that exists only on the other machine stays there.
REMADE = ("node_modules", ".venv", "venv", "target", "__pycache__", ".next", ".turbo", ".gradle", ".pytest_cache", ".mypy_cache")
SECRET_FILES = (".env", ".env.*", ".envrc", ".npmrc", ".netrc", ".pgpass", ".git-credentials", "*.pem", "*.key", "*.p12", "*.pfx",
                "*.jks", "*.kdbx", "*.gpg", "id_rsa*", "id_ed25519*", "id_ecdsa*", "credentials.json", "*service-account*.json")
NOT_SECRET = (".env.example", ".env.sample", ".env.template", "*.pub")
SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSW|CREDENTIAL|PRIVATE|(^|_)(KEY|AUTH|PASS|PW)(_|$)|API_?KEY", re.I)
OWN_NAME = re.compile(r"^(_|PWD|OLDPWD|SHLVL|HOME|USER|PATH|SHELL|TMPDIR|HOSTNAME|(CLAUDE|CODEX|PASEO|AGENTFEST|ANTHROPIC|OPENAI|SSH|GPG|MCP|NIX|HOMEBREW|OFFLOAD).*|.*_(SERVICE|PORT)(_.*)?)$")
GIT_WRITES = re.compile(r"(^|[;&|(]\s*|\s)git\s+(-C\s+\S+\s+)?(commit|push|pull|merge|rebase|checkout|switch|reset|restore|stash|add|am|cherry-pick|tag|worktree)\b")


def say(text):
    print(f"[offload] {text}", file=sys.stderr, flush=True)


def read(path):
    with open(path) as f:
        return f.read()


def write(path, text):
    """In one go, so that nobody reads half of it."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with open(new := f"{path}.{os.getpid()}.new", "w") as f:
        f.write(text)
    os.rename(new, path)


# -- what a machine has left --------------------------------------------------------------------


def vitals(span=0.5):
    """How busy this machine is. The CPU figures are the whole machine's, also inside a container."""
    def ticks():
        t = [int(x) for x in read("/proc/stat").split("\n", 1)[0].split()[1:9]]
        return t[3] + t[4], t[7], sum(t)

    before = ticks()
    time.sleep(span)
    idle, stolen, all_ = (b - a for a, b in zip(before, ticks()))
    cores = os.cpu_count()
    return {"name": os.environ.get("OFFLOAD_NAME", "here"), "cores": cores, "idle": round(cores * idle / max(all_, 1), 1), "stolen": round(100 * stolen / max(all_, 1)),
            "squeezed": squeezed(), "memory": free_memory(), "jobs": running("jobs"), "waiting": len(running("waiting"))}


def squeezed():
    """The share of the last 10 s in which something of ours waited for a CPU. Neighbours that give way to us do not count."""
    with suppress(OSError, AttributeError):
        return float(re.search(r"some avg10=([\d.]+)", read("/sys/fs/cgroup/cpu.pressure"))[1])
    return 0.0


def free_memory():
    """MB one more job could take: what the machine has, or less if this container's limit is nearer."""
    free = int(re.search(r"MemAvailable:\s+(\d+)", read("/proc/meminfo"))[1]) >> 10
    with suppress(OSError, ValueError):  # no limit: "max"
        stats = dict(line.split() for line in read("/sys/fs/cgroup/memory.stat").splitlines())
        used = int(read("/sys/fs/cgroup/memory.current")) - int(stats["inactive_file"]) - int(stats["active_file"])
        free = min(free, (int(read("/sys/fs/cgroup/memory.max")) - used) >> 20)
    return free


def calm(v, here=False):
    """Whether the CPU has something left. Here, beside the cluster's control plane, that takes more."""
    return v["stolen"] < 15 and v["idle"] >= 1.5 if here else v["stolen"] < 45 and v["squeezed"] < 25


def has_room(v, here=False):
    """Whether one more job fits. The first needs only memory, or nothing would run where others keep the CPU busy."""
    jobs = [j for j in v["jobs"] if not j["serves"] or time.time() - j["since"] < 60]  # (a server is mostly idle once it is up)
    if v["memory"] < SPARE_MB or any(time.time() - j["since"] < 3 for j in jobs):
        return False  # (a job that has only just started does not show in the figures yet)
    return not jobs or (calm(v, here) and len(jobs) < v["cores"])


# -- small tools: locks, and a register of what runs ----------------------------------------------


@contextmanager
def lock(name, how=fcntl.LOCK_EX):
    os.makedirs(f"{STATE}/locks", exist_ok=True)
    with open(f"{STATE}/locks/{name}", "w") as f:
        fcntl.flock(f, how)
        yield f


@contextmanager
def registered(kind, job):
    """Puts the job on the register for as long as this process lives: its file is there, and locked."""
    os.makedirs(f"{STATE}/{kind}", exist_ok=True)
    path = f"{STATE}/{kind}/{job['id']}"
    with open(path + ".new", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        json.dump(job, f)
        f.flush()
        os.rename(path + ".new", path)
        try:
            yield
        finally:
            os.unlink(path)


def running(kind):
    jobs = []
    for name in os.listdir(f"{STATE}/{kind}") if os.path.isdir(f"{STATE}/{kind}") else ():
        if name.endswith(".new"):
            continue
        with suppress(OSError, ValueError), open(f"{STATE}/{kind}/{name}") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
                os.unlink(f.name)  # nobody holds it: whoever ran it is gone
            except BlockingIOError:
                jobs.append(json.load(f))
    return sorted(jobs, key=lambda j: j["since"])


# -- running a job, on whichever machine this is --------------------------------------------------


@contextmanager
def turn(job, here=False, gone=lambda: False):
    """Waits until this machine has room, first come first served, and keeps the job on the register while it runs."""
    since, told = time.time(), False
    with registered("waiting", {**job, "since": since}):
        while running("waiting")[0]["id"] != job["id"] or not has_room(vitals(0.5 if running("jobs") else 0), here):
            if gone():
                sys.exit(LOST)
            if time.time() - since > PATIENCE:
                say(f"no room after {PATIENCE // 60} minutes. Try again later")
                sys.exit(BUSY)
            if not told and time.time() - since > 6:
                v = vitals()
                say(f"waiting for room: {len(v['jobs'])} running and {v['waiting']} waiting, {v['memory'] / 1024:.1f} GB free, {v['stolen']}% of the CPU withheld by the provider")
                told = True
            time.sleep(1)
        entry = registered("jobs", {**job, "since": time.time()})
        entry.__enter__()
    try:
        yield
    finally:
        entry.__exit__(None, None, None)


def descendants(pid):
    """Every living process below this one, also those that left its group: orphans come to us (see run)."""
    children = {}
    for p in filter(str.isdigit, os.listdir("/proc")):
        with suppress(OSError):
            state, parent = read(f"/proc/{p}/stat").rsplit(")", 1)[1].split()[:2]
            if state != "Z":
                children.setdefault(int(parent), []).append(int(p))
    found, look = [], [pid]
    while look:
        below = children.get(look.pop(), [])
        found += below
        look += below
    return found


def end_all(grace=4):
    """Ends every process we have started: asked first, then made to."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        until = time.time() + grace
        for p in descendants(os.getpid()):
            with suppress(OSError):
                os.kill(p, sig)
        while descendants(os.getpid()) and time.time() < until:
            time.sleep(0.1)


def run(command, cwd, env, started=None):
    """Runs one command to its end and returns (exit code, seconds of CPU). Whatever it leaves running is ended."""
    ctypes.CDLL(None).prctl(36, 1)  # PR_SET_CHILD_SUBREAPER: a daemon it starts becomes our child, so we find it
    argv = ["bash", "-c", command[0]] if len(command) == 1 else command
    try:
        child = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE if started else None, start_new_session=bool(started))
    except OSError as e:
        say(f"cannot run {argv[0]}: {e.strerror}")
        return 127, 0
    try:
        if started:
            started(child)
        _, status, used = os.wait4(child.pid, 0)
    finally:
        end_all()
    child.returncode = os.waitstatus_to_exitcode(status)
    return (child.returncode if child.returncode >= 0 else 128 - child.returncode), round(used.ru_utime + used.ru_stime)


def snapshot(roots):
    """Everything under the roots except .git: path -> what differs once somebody has written to it."""
    seen, look = {}, list(roots)

    def note(path, st):
        if stat.S_ISDIR(st.st_mode):
            seen[path] = "folder"
            look.append(path)
        elif stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode):
            seen[path] = (st.st_ctime_ns, st.st_ino, st.st_size)

    for root in list(look):
        look.remove(root)
        with suppress(OSError):
            note(root, os.lstat(root))
    while look:
        with suppress(OSError), os.scandir(look.pop()) as entries:
            for e in entries:
                if e.name != ".git":
                    with suppress(OSError):
                        note(e.path, e.stat(follow_symlinks=False))
    return seen


# -- the other machine's side: offload --worker ... -----------------------------------------------


def worker(verb, *args):
    if verb == "vitals":
        print(json.dumps(vitals()))
    elif verb == "run":
        serve(json.loads(sys.stdin.buffer.readline()))
    elif verb == "result":  # what the job changed, once
        path = f"{STATE}/results/{args[0]}"
        print(read(path))
        os.unlink(path)
    elif verb == "drain":  # before this machine's pod stops: let what runs here finish
        while running("jobs"):
            time.sleep(2)


def serve(job):
    """Runs one job for another machine. Our stdin carries the command's input and is its lifeline: when it closes, whoever asked is gone."""
    line = select.poll()
    line.register(0, select.POLLHUP | select.POLLRDHUP)

    def started(child):
        threading.Thread(target=lambda: line.poll() and end_all(), daemon=True).start()
        threading.Thread(target=feed, args=[child.stdin], daemon=True).start()

    def feed(pipe):
        with suppress(OSError, ValueError):
            while size := int.from_bytes(sys.stdin.buffer.read(4)):
                pipe.write(sys.stdin.buffer.read(size))
                pipe.flush()
        pipe.close()

    for folder in job["make"]:
        os.makedirs(folder, exist_ok=True)
    stamp(job["folders"])
    with suppress(OSError):  # short of memory, the kernel ends the job, not the machine's way in
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("800")
    result = {"code": BUSY, "seconds": 0, "cpu": 0, "changed": [], "deleted": []}
    try:
        with turn({k: job[k] for k in ("id", "command", "folders", "serves")}, gone=lambda: line.poll(0)):
            before, began = snapshot(job["watch"]), time.time()
            code, cpu = run(job["command"], job["cwd"], {**os.environ, **job["env"], "OFFLOAD": "1"}, started)
            took, after = time.time() - began, snapshot(job["watch"])
            result = {"code": code, "seconds": round(took), "cpu": cpu, "changed": [p for p, now in after.items() if before.get(p) != now],
                      "deleted": [p for p in before if p not in after]}
    finally:
        for path in job["secrets"]:
            with suppress(OSError):
                os.unlink(path)
        write(f"{STATE}/results/{job['id']}", json.dumps(result))
    stamp(job["folders"])
    tidy()
    sys.stdout.flush()
    os._exit(0)  # (the feeding thread still waits on stdin)


def stamp(folders):
    """Notes that these copies were in use just now."""
    for folder in folders:
        write(f"{STATE}/copies/{quote(folder, safe='')}", "")


def tidy():
    """Drops the copies nobody has used for a while; while the disk is short, for an hour: what changed in one may still be on its way back."""
    in_use = {f for j in running("jobs") + running("waiting") for f in j["folders"]}
    for used in sorted(glob.glob(f"{STATE}/copies/*"), key=os.path.getmtime):
        folder, idle = unquote(os.path.basename(used)), time.time() - os.path.getmtime(used)
        if folder not in in_use and idle > (3600 if shutil.disk_usage(HOME).free < 20 << 30 else KEEP_DAYS * 86400):
            shutil.rmtree(folder, ignore_errors=True)
            os.unlink(used)
    for result in glob.glob(f"{STATE}/results/*"):  # (of those who went away before they read it)
        if time.time() - os.path.getmtime(result) > 86400:
            os.unlink(result)


# -- what a command needs -----------------------------------------------------------------------

NAMED = re.compile(r"(?<![\w.:/~$}%-])(~|\$HOME|\$\{HOME\}|\.\.(?=/))?((?:/[\w.@%+~-]+)+)")
IMPORTED = re.compile(r"""['"](\.\.?/[\w./@%+~-]+)['"]""")
SCRIPT = re.compile(r"\.(([cm]?[jt]sx?)|py|sh|bash|json|toml|ya?ml)$|(^|/)[\w-]+$")
IN_THE_IMAGE = (f"{HOME}/.nix-profile", f"{HOME}/.local/state/nix")  # the same on every machine


def within(path, folders):
    return any(path == f or path.startswith(f + "/") for f in folders)


def may_go(path):
    """Whether this may leave the machine: a project or a temporary folder, nothing broader or more private."""
    if within(path, map(os.path.expanduser, config()["keepHere"])):
        return False
    if path.startswith(f"{HOME}/.cache/scratch/") or re.match(r"/tmp/[^/]", path):
        return True
    return re.match(re.escape(HOME) + r"/[^./][^/]*/[^/]", path) is not None


def is_broad(path):
    """A folder of projects, like the home or ~/personal: a chat often starts in one, and never needs all of it."""
    return path in ("/", "/tmp", HOME) or (os.path.dirname(path) == HOME and path[len(HOME) + 1] != "." and not within(path, map(os.path.expanduser, config()["keepHere"])))


def project(path):
    """The folder a path makes sense in: its git repository, else its top folder in /tmp or in a folder of projects. None for a lone file."""
    at = path
    while at not in ("/", HOME):
        if os.path.lexists(f"{at}/.git"):
            return at
        at = os.path.dirname(at)
    top = re.match(rf"(/tmp|{re.escape(HOME)}/\.cache/scratch|{re.escape(HOME)}/[^./][^/]*)/[^/]+", path)
    return top[0] if top and os.path.isdir(top[0]) else None


def is_secret(name):
    return any(fnmatch.fnmatch(name, p) for p in SECRET_FILES) and not any(fnmatch.fnmatch(name, p) for p in NOT_SECRET)


class Needs:
    """What has to be on the other machine for a command: folders, single files, and paths it may yet write."""

    def __init__(self, command, cwd, extra=()):
        self.folders, self.files, self.outputs, self.asked, self.variables = set(), set(), set(), [], []
        self.private = set()  # what it needs that must not leave
        for name in extra:
            if not os.path.lexists(path := os.path.abspath(os.path.expanduser(name))):
                if name not in os.environ:
                    sys.exit(f"offload: --with {name}: no such file, folder or variable")
                self.variables.append(name)
                continue
            self.asked.append(path)
            if not may_go(path):
                self.private.add(path)
            self.folder(path) if os.path.isdir(path) else self.file(path, scan=False)
        text = " ".join(command)
        if not is_broad(cwd):
            self.private |= set() if may_go(cwd) else {cwd}
            self.folder(project(cwd) or cwd)
        else:
            for word in re.split(r"[\s'\"=;|&()<>]+", text):
                if word and os.path.lexists(path := os.path.normpath(os.path.join(cwd, word))):
                    self.named(path)
        for path in self.paths(text, cwd):
            if within(path, [HOME]) and os.path.lexists(path) and not may_go(path) and not within(path, IN_THE_IMAGE):
                self.private.add(path)
            self.named(path)

    def has(self, path):
        return path in self.files or within(path, self.folders)

    def folder(self, path):
        if self.has(path) or not may_go(path):
            return
        self.folders = {f for f in self.folders if not f.startswith(path + "/")} | {path}
        with suppress(OSError):  # a worktree keeps its history in the main checkout
            main = re.match(r"gitdir: (.*/\.git)/worktrees/", read(f"{path}/.git"))
            if main and may_go(main[1]):
                self.folders.add(main[1])
        self.links(path)

    def links(self, folder, depth=3):
        """In a worktree, node_modules is often a link to another checkout's: that one has to come too."""
        with suppress(OSError), os.scandir(folder) as entries:
            for e in entries:
                if e.name in REMADE:
                    if e.is_symlink() and e.is_dir():
                        self.folder(os.path.realpath(e.path))
                elif depth > 1 and e.name != ".git" and e.is_dir(follow_symlinks=False):
                    self.links(e.path, depth - 1)

    def file(self, path, scan=True):
        if self.has(path) or not may_go(path):
            return
        self.files.add(path)
        if os.path.islink(path):
            self.named(os.path.realpath(path))
        with suppress(OSError, UnicodeDecodeError):
            if scan and SCRIPT.search(path) and os.stat(path).st_size < 1 << 18 and len(self.files) < 300:
                text = read(path)
                for other in self.paths(text, os.path.dirname(path)):
                    self.named(other)
                for near in IMPORTED.findall(text):
                    near = os.path.normpath(os.path.join(os.path.dirname(path), near))
                    for end in ("", ".js", ".mjs", ".cjs", ".ts", ".json", "/index.js"):
                        if os.path.isfile(near + end):
                            self.file(near + end)
                            break

    def paths(self, text, cwd):
        for start, rest in NAMED.findall(text):
            path = (HOME if start in ("~", "$HOME", "${HOME}") else os.path.dirname(cwd) if start == ".." else "") + rest
            yield os.path.normpath(path).rstrip(".")

    def named(self, path):
        """A path in the command, or in a script it runs: with its project, its package, or by itself."""
        if self.has(path) or not may_go(path):
            return
        if package := re.match(r"(.*?/node_modules)/((?:@[^/]+/)?[^/]+)", path):
            if os.path.isdir(package[0]):
                return self.package(package[1], package[2])
        if (whole := project(path)) and (os.path.exists(f"{whole}/.git") or weigh(whole, LARGE)[0] < LARGE):
            return self.folder(whole)
        if os.path.isdir(path):
            self.folder(path)
        elif os.path.isfile(path):
            self.file(path)
        else:
            self.outputs.add(path)

    def package(self, modules, name):
        """One package of another project's node_modules, and the packages it depends on."""
        if os.path.isdir(folder := f"{modules}/{name}") and folder not in self.folders:
            self.folders.add(folder)
            with suppress(OSError, ValueError):
                about = json.loads(read(f"{folder}/package.json"))
                for needed in {**about.get("dependencies", {}), **about.get("optionalDependencies", {})}:
                    self.package(modules, needed)


def carried_env(asked=()):
    """The variables set since this container started, and the names of those that stay because they look secret."""
    base = {}
    with suppress(OSError):
        base = dict(e.split("=", 1) for e in read("/proc/1/environ").split("\0") if "=" in e)
    new = {k: v for k, v in os.environ.items() if base.get(k) != v and not OWN_NAME.match(k)}
    stay = [k for k in new if SECRET_NAME.search(k) and k not in asked]
    return {k: v for k, v in new.items() if k not in stay}, stay


# -- the other machines, seen from here ---------------------------------------------------------


@cache
def config():
    known = {"workers": "", "hostKey": "", "key": "~/.ssh/keys/personal.pem", "keepHere": []}
    with suppress(FileNotFoundError):
        known.update(json.loads(read(CONFIG)))
    return known


class Machine:
    """One worker: a pod on another server, reached over ssh through one connection that stays open."""

    def __init__(self, address, port):
        self.address, self.port, self.vitals, self.name = address, port, None, address

    def ssh(self, *words):
        c = config()
        options = {"Port": self.port, "IdentityFile": os.path.expanduser(c["key"]), "IdentitiesOnly": "yes",
                   "HostKeyAlias": "offload", "UserKnownHostsFile": f"{STATE}/known_hosts", "GlobalKnownHostsFile": "/dev/null",
                   "StrictHostKeyChecking": "yes", "ControlPath": f"{STATE}/%h", "BatchMode": "yes", "ConnectTimeout": "5",
                   "ServerAliveInterval": "10", "ServerAliveCountMax": "6", "LogLevel": "ERROR"}
        return ["ssh", "-F", "/dev/null", *(f"-o{k}={v}" for k, v in options.items()), *words]

    def call(self, *words, timeout=10):
        return subprocess.run(self.ssh(self.address, shlex.join(["offload", "--worker", *words])), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=timeout, check=True).stdout

    def connect(self):
        """Opens the shared connection unless one is up. By itself, so that no command's output stays tied to it."""
        with lock(f"connect-{self.address}"):
            quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
            if subprocess.run(self.ssh("-O", "check", self.address), timeout=5, **quiet).returncode:
                subprocess.run(self.ssh("-MNf", "-oControlPersist=15m", self.address), timeout=12, start_new_session=True, check=True, **quiet)

    def look(self):
        with suppress(OSError, ValueError, subprocess.SubprocessError):
            self.connect()
            self.vitals = json.loads(self.call("vitals"))
            self.name = self.vitals.get("name", self.address)
        return self


def machines():
    """The workers that answer, asked all at once."""
    host, _, port = config()["workers"].rpartition(":")
    if not host:
        return []
    write(f"{STATE}/known_hosts", f"offload {config()['hostKey']}\n")
    try:
        found = sorted({a[4][0] for a in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)})
    except OSError:
        return []
    all_ = [Machine(a, port) for a in found]
    asks = [threading.Thread(target=m.look) for m in all_]
    [t.start() for t in asks]
    [t.join() for t in asks]
    return [m for m in all_ if m.vitals]


def choose(found, folders, only=None):
    """The machine for this job, or None for this one: where its folder is in use already, else one with room, the least crowded first."""
    if only == "here" or not found:
        return None
    if only and not (found := [m for m in found if m.name == only]):
        sys.exit(f"offload: {only} does not answer")
    sent, warm = running("sent"), {on for f, on in warmth().items() if f in folders}

    def order(m):
        ours, there = [j for j in sent if j["on"] == m.name], len(m.vitals["jobs"]) + m.vitals["waiting"]
        in_use = any(folders & set(j["folders"]) for j in ours)
        room = has_room(m.vitals) and len(ours) <= there  # (more of ours than it knows of: one is still on its way)
        return not in_use, not room, 0 if room else max(there, len(ours)), not calm(m.vitals), m.name not in warm, -m.vitals["idle"]

    best = min(found, key=order)
    if not only and order(best)[:2] == (True, True) and not running("jobs") and calm(vitals(), here=True):
        return None  # they are all full, and this machine has a quiet moment
    return best


# -- sending a job, and bringing back what it changed ---------------------------------------------


def weigh(folder, enough=TOO_BIG):
    """Bytes in a folder, and the secrets in it, which do not go along. Stops counting when it is enough."""
    total, secrets, look = 0, [], [folder]
    while look and total < enough:
        with suppress(OSError), os.scandir(look.pop()) as entries:
            for e in entries:
                if e.is_dir(follow_symlinks=False):
                    look.append(e.path)
                elif e.is_file(follow_symlinks=False):
                    total += e.stat().st_size
                    if is_secret(e.name) and "/node_modules/" not in e.path:
                        secrets.append(e.path)
    return total, secrets


class NotStarted(Exception):
    """The command has not begun on the other machine, so it may still run here."""


class Sending:
    """One job on another machine: what it needs goes there, it runs, and what it changed comes back."""

    def __init__(self, machine, command, cwd, needs, ports=()):
        self.to, self.command, self.cwd, self.needs, self.ports = machine, command, cwd, needs, ports
        self.id = uuid.uuid4().hex[:12]
        self.env, self.stay = carried_env(needs.variables)
        self.rsync = ["rsync", "-e", shlex.join(machine.ssh()), "--no-implied-dirs", "--compress", "--compress-choice=zstd", "--compress-level=1", "--timeout=90"]

    def go(self):
        self.announce()
        with self.folders_locked() as (alone, share):
            began = time.time()
            try:
                sent = self.push(alone)
            except OSError as e:
                raise NotStarted(e)
            share()
            warmth(self.needs.folders, self.to.name)
            self.run()
            if not (result := self.result()):
                say(f"lost {self.to.name} on the way: nothing came back. Run it again")
                return LOST
            back = self.pull(result, began)
        say(f"{self.to.name}: {result['seconds']} s, {result['cpu']} s of CPU; sent {sent / 1e6:.1f} MB, {back} file{'s'[:back != 1]} came back")
        return result["code"]

    def announce(self):
        """What goes for the first time may take a moment, and what does not go may be missed."""
        new = [(f, *weigh(f)) for f in self.needs.folders if warmth().get(f) != self.to.name]
        if big := [f for f, size, _ in new if size >= TOO_BIG]:
            sys.exit(f"offload: over {TOO_BIG >> 30} GB: {some(big)}. Work in a smaller folder and name what else it needs with --with, or run it here: --on here")
        if (size := sum(size for _, size, _ in new)) > 50 << 20:
            say(f"first time on {self.to.name}: sending {size >> 20} MB")
        if stay := [os.path.relpath(p, self.cwd) for _, _, secrets in new for p in secrets if p not in self.needs.asked] + self.stay:
            say(f"stayed here, they look like secrets: {some(stay)} (--with NAME sends one)")
        if input_waits() and not self.reads_input():
            say("its input stayed here: name it with - (as in 'cat - | …'), or give a script as offload - <<'END'")

    @contextmanager
    def folders_locked(self):
        """Says which folders no other job of ours is using on that machine; only there may a push delete."""
        os.makedirs(f"{STATE}/locks", exist_ok=True)
        held, alone = [], set()
        for folder in sorted(self.needs.folders):  # (in one order, so that two of us never wait for each other)
            held.append(f := open(f"{STATE}/locks/{self.to.name}-{hashlib.sha1(folder.encode()).hexdigest()[:16]}", "w"))
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                alone.add(folder)
            except BlockingIOError:
                fcntl.flock(f, fcntl.LOCK_SH)
        try:
            yield alone, lambda: [fcntl.flock(f, fcntl.LOCK_SH) for f in held]
        finally:
            [f.close() for f in held]

    def push(self, alone):
        rules = [f"+ {p}" for p in self.needs.asked if is_secret(os.path.basename(p))]
        rules += [f"+ {name}/**" for name in REMADE] + [f"+ {p}" for p in NOT_SECRET] + [f"- {p}" for p in SECRET_FILES] + [f"P {name}/" for name in REMADE]
        rules += [f"P {folder}/**" for folder in self.needs.folders - alone]
        paths = sorted(self.needs.folders | self.needs.files)
        if not paths:
            return 0
        # (the whole list at once: folder by folder, 20,000 files took 5.6 s instead of 1.6 s over a line of 200 ms)
        done = subprocess.run([*self.rsync, "-rlptR", "--no-inc-recursive", "--delete-before", "--stats", *(f"--filter={r}" for r in rules), *paths, f"{self.to.address}:/"],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True)
        if done.returncode not in (0, 24):  # 24: a file went away meanwhile, as files do while people work
            raise OSError(f"sending failed: {(done.stderr.strip() or str(done.returncode)).splitlines()[-1]}")
        return int(re.search(r"Total bytes sent: ([\d,]+)", done.stdout)[1].replace(",", ""))

    def run(self):
        """Runs the command there; its output goes straight to ours."""
        needs = self.needs
        job = {"id": self.id, "command": self.command, "cwd": self.cwd, "env": self.env, "serves": bool(self.ports), "folders": sorted(needs.folders),
               "make": sorted({self.cwd} | {d for d in map(os.path.dirname, needs.outputs) if os.path.isdir(d)}),
               "watch": sorted(p for p in needs.folders | needs.files | needs.outputs if not p.endswith("/.git")),
               "secrets": [p for p in needs.asked if is_secret(os.path.basename(p))]}
        with self.forwarded():
            ssh = subprocess.Popen(self.to.ssh(self.to.address, "offload --worker run"), stdin=subprocess.PIPE)
            ssh.stdin.write(json.dumps(job).encode() + b"\n")
            threading.Thread(target=self.feed, args=(ssh.stdin,), daemon=True).start()
            try:
                ssh.wait()
            finally:  # also when we are being stopped: the job stops with us
                ssh.kill()

    @contextmanager
    def forwarded(self):
        for port in self.ports:
            if subprocess.run(self.to.ssh("-O", "forward", "-L", f"127.0.0.1:{port}:localhost:{port}", self.to.address), stdout=subprocess.DEVNULL).returncode:
                sys.exit(f"offload: port {port} is in use on this machine")
        try:
            yield
        finally:
            for port in self.ports:
                subprocess.run(self.to.ssh("-O", "cancel", "-L", f"127.0.0.1:{port}:localhost:{port}", self.to.address), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def reads_input(self):
        """Only a command that names its input gets ours: as with ssh, a loop's list would vanish into it otherwise."""
        return any(word in ("-", "/dev/stdin") for part in self.command for word in part.split())

    def feed(self, pipe):
        with suppress(OSError):
            while self.reads_input() and (data := sys.stdin.buffer.read1(1 << 16)):
                pipe.write(len(data).to_bytes(4) + data)
                pipe.flush()
            pipe.write(bytes(4))
            pipe.flush()  # and stays open: closing it is how the other end learns that we are gone

    def result(self):
        for wait in (0, 2, 5):
            time.sleep(wait)
            with suppress(OSError, ValueError, subprocess.SubprocessError):
                self.to.connect()
                return json.loads(self.to.call("result", self.id, timeout=60))

    def pull(self, result, since):
        """Brings the changed files back, except where somebody changed the same file here meanwhile."""
        stays = {}  # node_modules and the like that exist only there

        def stays_there(path):
            for made in re.finditer(rf"/({'|'.join(map(re.escape, REMADE))})(?=/|$)", path):
                return stays.setdefault(path[:made.end()], not os.path.lexists(path[:made.end()]))

        def touched(path):
            with suppress(OSError):
                st = os.lstat(path)
                return st.st_ctime > since and not stat.S_ISDIR(st.st_mode)

        changed = [p for p in result["changed"] if not stays_there(p)]
        deleted = [p for p in result["deleted"] if not stays_there(p)]
        ours = [p for p in changed + deleted if touched(p)]
        fetch = sorted(set(changed) - set(ours))
        if fetch:
            done = subprocess.run([*self.rsync, "-lptd", "--from0", "--files-from=-", f"{self.to.address}:/", "/"],
                                  input="\0".join(p.lstrip("/") for p in fetch).encode(errors="surrogateescape"), capture_output=True)
            if done.returncode not in (0, 24):
                raise OSError(f"bringing files back failed: {done.stderr.decode(errors='replace').strip()[-300:]}")
        for path in sorted(set(deleted) - set(ours), reverse=True):  # (a folder comes after what was in it)
            with suppress(OSError):
                os.rmdir(path) if os.path.isdir(path) and not os.path.islink(path) else os.unlink(path)
        if ours:
            say(f"changed here meanwhile, so yours were kept: {some(ours)}")
        if left := [os.path.relpath(p, self.cwd) for p, there in stays.items() if there]:
            say(f"stays on {self.to.name}, ready for the next run: {some(left)}")
        return len(fetch)


def some(names):
    return ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")


def input_waits():
    """Whether somebody gave us input: a file, or a pipe with something in it."""
    with suppress(OSError):
        st = os.fstat(0)
        if stat.S_ISREG(st.st_mode):
            return st.st_size > os.lseek(0, 0, os.SEEK_CUR)
        return stat.S_ISFIFO(st.st_mode) and any(fcntl.ioctl(0, termios.FIONREAD, bytes(4)))


def warmth(folders=(), name=None):
    """Which machine each folder went to last, and takes a note of new ones."""
    with lock("warm"):
        known = {}
        with suppress(OSError, ValueError):
            known = json.loads(read(f"{STATE}/warm.json"))
        if folders:
            known = {f: on for f, on in {**known, **dict.fromkeys(folders, name)}.items() if os.path.isdir(f)}
            write(f"{STATE}/warm.json", json.dumps(known))
        return known


# -- the command line ---------------------------------------------------------------------------


def status():
    rows = [("machine", "idle cores", "withheld", "free memory", "running")]
    found = machines()
    mine = vitals()
    for name, v in [(m.name, m.vitals) for m in found] + [("here", mine)]:
        jobs = "; ".join(f"{shlex.join(j['command'])[:60]} ({(time.time() - j['since']) / 60:.0f} min)" for j in v["jobs"]) or "-"
        rows.append((name, f"{v['idle']} of {v['cores']}", f"{v['stolen']}%", f"{v['memory'] / 1024:.1f} GB", jobs))
    widths = [max(len(r[i]) for r in rows) for i in range(4)]
    for r in rows:
        print("  ".join([*(c.ljust(w) for c, w in zip(r, widths)), r[4]]))
    if not found:
        print("No other machine answers: commands run here.")


def main(argv):
    extra, ports, only = [], [], None
    while argv and argv[0].startswith("-") and argv != ["-"]:
        option = argv.pop(0)
        if option == "--worker":
            return worker(*argv)
        if option == "--status":
            return status()
        if option == "--":
            break
        if option not in ("--with", "--port", "--on") or not argv:
            print(__doc__.strip())
            return 0 if option in ("-h", "--help") else 2
        value = argv.pop(0)
        if option == "--with":
            extra.append(value)
        elif option == "--port":
            ports.append(int(value))
        else:
            only = value
    if argv == ["-"]:
        argv = [sys.stdin.read()]
    if not "".join(argv).strip():
        print(__doc__.strip())
        return 2
    if os.environ.get("OFFLOAD"):  # already where it should run
        return run(argv, os.getcwd(), os.environ)[0]
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda n, _: sys.exit(128 + n))
    cwd = os.getcwd()
    needs = Needs(argv, cwd, extra)
    if only != "here":
        if GIT_WRITES.search(" ".join(argv)):
            sys.exit("offload: a change to git's history would stay on the other machine. Run git here, and offload the rest")
        if needs.private:
            say(f"runs here: {some(sorted(needs.private))} must not leave this machine")
            only = "here"
    found = [] if only == "here" else machines()
    with ExitStack() as held:
        with lock("choose"):
            if to := choose(found, needs.folders, only):
                held.enter_context(registered("sent", {"id": uuid.uuid4().hex[:12], "since": time.time(), "on": to.name, "folders": sorted(needs.folders)}))
        if to:
            try:
                return Sending(to, argv, cwd, needs, ports).go()
            except NotStarted as e:
                say(f"{to.name}: {e}")
                if only:
                    return LOST
                say("running it here instead")
            except OSError as e:
                say(f"{to.name}: {e}")
                return LOST
    with turn({"id": uuid.uuid4().hex[:12], "command": argv, "folders": [], "serves": bool(ports)}, here=True):
        os.nice(10)
        return run(argv, cwd, {**os.environ, "OFFLOAD": "1"})[0]


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
