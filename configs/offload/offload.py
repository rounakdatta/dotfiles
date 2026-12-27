#!/usr/bin/env python3
"""Run a heavy command on the machine with the most room, as if it ran here.

  offload npm test                          in this folder; what it changes comes back
  offload 'npm ci && npm test | tail -40'   quote anything with && | > ; or *
  offload - <<'END'                         or give a longer script this way
  offload --port 5173 npm run dev           its port 5173 answers here too, on 127.0.0.1
  offload --with ~/personal/lib npm test    one more folder, file or variable it needs, or file it makes (repeatable)
  offload --on NAME npm test                on that machine only ("here" is this one)
  offload --status                          the machines, and what runs on them

It sends the git repository you are in (or this folder) and whatever the command names, runs the
command at the same path on another machine, shows its output as it comes, brings back the files it
changed, and exits with its code. A background process ends with the command. When no other machine
answers, or the command needs something that must not leave this one, it runs here. When all are
full it waits its turn.

These never leave: dot-folders of the home, the folders in keepHere (~/.config/offload.json) and other
copies of the repositories there, and files and variables that look like secrets, unless --with names
them. What a command replaces or deletes here is kept in ~/.cache/offload/pulled for three days.
"""
import ctypes, fcntl, fnmatch, glob, hashlib, json, os, re, select, shlex, shutil, signal, socket, stat, subprocess, sys, termios, threading, time, uuid
from contextlib import ExitStack, contextmanager, suppress
from functools import cache

HOME = os.path.expanduser("~")
STATE = f"{HOME}/.cache/offload"
CONFIG = f"{HOME}/.config/offload.json"
SPARE_MB = 2048  # a job starts only where this much memory is free
PATIENCE = 1200  # seconds to wait for a turn before giving up
KEEP_DAYS = 3  # how long the others keep a copy nobody uses, and this one what a command has replaced
TOO_BIG, LARGE = 3 << 30, 300 << 20  # bytes: more never goes; more goes only as far as the command names it
BUSY, LOST = 75, 76  # exit codes of our own: no room in time; the other machine, or whoever asked, went away

# Folders a tool can always make again. One that exists only on the other machine stays there.
REMADE = ("node_modules", ".venv", "venv", "target", "__pycache__", ".next", ".turbo", ".gradle", ".pytest_cache", ".mypy_cache")
NOT_OURS = ("node_modules", ".venv", "venv", ".git")  # a tool's own files: none of our secrets, whatever they are called
SECRET_FILES = (".env", ".env.*", ".env-*", "*.env", ".envrc", ".dev.vars", "*.tfvars", ".npmrc", ".netrc", ".pgpass", ".git-credentials", "*.pem", "*.key", "*.p12",
                "*.pfx", "*.jks", "*.kdbx", "*.gpg", "id_rsa*", "id_ed25519*", "id_ecdsa*", "credentials.json", "*service-account*.json")
NOT_SECRET = ("*.example", "*.sample", "*.template", "*.pub")
LOOSE = re.compile(r"[^.].*\.\w{1,7}")  # how somebody names a file of theirs, and a tool's temporary ones are not called
SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSW|CREDENTIAL|PRIVATE|SESSION|COOKIE|(^|_)(KEY|AUTH|PASS|PW|PAT)(_|$)|API_?KEY", re.I)
SECRET_VALUE = re.compile(r"://[^/@\s]*:[^/@\s]+@")  # an address with a password in it
OWN_NAME = re.compile(r"^(_|PWD|OLDPWD|SHLVL|HOME|USER|PATH|SHELL|TMPDIR|HOSTNAME|(CLAUDE|CODEX|PASEO|AGENTFEST|ANTHROPIC|OPENAI|SSH|GPG|MCP|NIX|HOMEBREW|OFFLOAD).*|.*_(SERVICE|PORT)(_.*)?)$")
GIT_WRITES = re.compile(r"(^|[;&|(\s])git\s+((-c|-C)\s+\S+\s+|--?[\w-]+(=\S+)?\s+)*"
                        r"(add|am|checkout|cherry-pick|clone|commit|fetch|init|merge|mv|pull|push|rebase|reset|restore|revert|rm|stash|submodule|switch|tag|worktree)\b")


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
    seen, look = {}, []

    def note(path, st):
        if stat.S_ISDIR(st.st_mode):
            seen[path] = "folder"
            look.append(path)
        elif stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode):
            seen[path] = (st.st_ctime_ns, st.st_ino, st.st_size)

    for root in roots:
        with suppress(OSError):
            note(root, os.lstat(root))
    while look:
        with suppress(OSError), os.scandir(look.pop()) as entries:
            for e in entries:
                if e.name != ".git":
                    with suppress(OSError):
                        note(e.path, e.stat(follow_symlinks=False))
    return seen


def changes(before, roots, loose, since):
    """What has happened under the roots, and the new files loose in those other folders: a script may have made up their names."""
    def is_gone(path):  # rather than in a folder that we may no longer read
        try:
            os.lstat(path)
        except (FileNotFoundError, NotADirectoryError):
            return True
        except OSError:
            return False

    after = snapshot(roots)
    new = [p for p, now in after.items() if before.get(p) != now]
    for folder in loose:
        with suppress(OSError), os.scandir(folder) as entries:
            new += [e.path for e in entries if e.path not in after and LOOSE.fullmatch(e.name) and e.is_file(follow_symlinks=False) and e.stat().st_ctime > since]
    lost = [p for p in roots if before.get(p) == "folder" and p not in after]  # a whole project: an accident rather than a wish
    return {"files": [p for p in new if after.get(p) != "folder"], "folders": [p for p in new if after.get(p) == "folder"],
            "deleted": [p for p in before if p not in after and is_gone(p) and not within(p, lost)]}


# -- the other machine's side: offload --worker ... -----------------------------------------------


def worker(verb, *args):
    if verb == "vitals":  # and what is about to be sent
        stamp(filter(os.path.isdir, args))
        print(json.dumps(vitals()))
    elif verb == "run":
        serve(json.loads(sys.stdin.buffer.readline()))
    elif verb == "result":
        print(read(f"{STATE}/results/{args[0]}"))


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

    for path in job["clear"]:  # what an earlier command left where this one is going to write
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        elif os.path.lexists(path):
            os.unlink(path)
    for folder in job["make"]:
        os.makedirs(folder, exist_ok=True)
    stamp(job["folders"])
    with suppress(OSError), open("/proc/self/oom_score_adj", "w") as f:
        f.write("1000")  # short of memory, the kernel ends the job, not the machine's way in
    result = {"code": BUSY, "seconds": 0, "cpu": 0, "files": [], "folders": [], "deleted": []}
    try:
        with turn({k: job[k] for k in ("id", "command", "folders", "secrets", "serves")}, gone=lambda: line.poll(0)):
            before, began = snapshot(job["watch"]), time.time()
            code, cpu = run(job["command"], job["cwd"], {**os.environ, **job["env"], "OFFLOAD": "1"}, started)
            result = {"code": code, "seconds": round(time.time() - began), "cpu": cpu, **changes(before, job["watch"], job["loose"], began)}
    finally:
        for path in set(job["secrets"]).difference(*(j["secrets"] for j in running("jobs") + running("waiting"))):
            with suppress(OSError):
                os.unlink(path)
        write(f"{STATE}/results/{job['id']}", json.dumps(result))
    stamp(job["folders"])
    tidy()
    sys.stdout.flush()
    os._exit(0)  # (the feeding thread still waits on stdin)


def stamp(folders):
    """Notes that these copies are in use just now."""
    with lock("copies"):
        for folder in folders:
            write(f"{STATE}/copies/{hashlib.sha1(folder.encode()).hexdigest()}", folder)


def tidy():
    """Drops the copies nobody has used for some days, or for an hour while the disk is short. Not one that lies in, or around, a copy in use."""
    age, old = lambda path: time.time() - os.path.getmtime(path), []
    with lock("copies"):
        marks = {read(m): m for m in glob.glob(f"{STATE}/copies/*")}
        busy = [f for j in running("jobs") + running("waiting") for f in j["folders"]] + [f for f, m in marks.items() if age(m) < 3600]
        for folder, mark in marks.items():
            if age(mark) > (3600 if shutil.disk_usage(HOME).free < 20 << 30 else KEEP_DAYS * 86400) and not any(overlap(folder, f) for f in busy):
                os.unlink(mark)
                with suppress(OSError):  # out of the way first: a new copy must not meet one that is half gone
                    os.rename(folder, f"{folder}.{os.getpid()}.old")
                    old.append(f"{folder}.{os.getpid()}.old")
    for folder in old:
        shutil.rmtree(folder, ignore_errors=True)
    for result in glob.glob(f"{STATE}/results/*"):
        with suppress(OSError):
            if age(result) > 86400:
                os.unlink(result)


# -- what a command needs -----------------------------------------------------------------------

NAMED = re.compile(r"(?:(?<![\w.:/~$}%-])|(?<=file://))(~|\$HOME|\$\{HOME\}|\.\.(?=/))?((?:/[\w.@%+~-]+)+)")
WORD = re.compile(r"""(?<![^\s'"=;|&()<>])[\w.~$][^\s'"=;|&()<>]*""")
CD = re.compile(r"(?:^|(?<=[\s;&|(]))cd\s+([^\s;&|)]+)")
IMPORTED = re.compile(r"""['"](\.\.?/[\w./@%+~-]+)['"]""")
SCRIPT = re.compile(r"\.(([cm]?[jt]sx?)|py|sh|bash|json|toml|ya?ml)$|(^|/)[\w-]+$")
IN_THE_IMAGE = (f"{HOME}/.nix-profile", f"{HOME}/.local/state/nix")  # the same on every machine


def within(path, folders):
    return any(path == f or path.startswith(f + "/") for f in folders)


def overlap(a, b):
    return within(a, [b]) or within(b, [a])


def shelf():
    """Where projects are: each thing directly on a shelf is one. (/tmp/claude-…: Claude Code's own, one for each chat.)"""
    home = re.escape(HOME)
    return rf"(?:/tmp/claude-\d+/[^/]+/[^/]+|/tmp(?!/claude-\d)|{home}/\.cache/scratch|{home}/[^./][^/]*)"


def kept(path):
    """Whether this is in a folder that stays here, or among Claude Code's temporary files for one."""
    folders = [os.path.expanduser(f) for f in config()["keepHere"]]
    return within(path, folders) or any(re.match(rf"/tmp/claude-\d+/{re.sub('[^A-Za-z0-9]', '-', f)}", path) for f in folders)


def may_go(path):
    """Whether this may leave the machine: a project or a temporary folder, or something in one. Nothing broader or more private, also not by way of a link."""
    real = os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))
    return all(re.match(shelf() + "/[^/]", p) and not kept(p) for p in (path, real))


def is_broad(path):
    """A shelf, or something above it: a chat often starts in one, and never needs all of it."""
    return path in ("/", HOME) or (re.fullmatch(shelf() + r"|/tmp/claude-\d+(/[^/]+)?", path) is not None and not kept(path))


def project(path):
    """The folder a path makes sense in: its git repository, else its top folder on the shelf. None for a lone file."""
    at = path
    while may_go(at):
        if os.path.lexists(f"{at}/.git"):
            return at
        at = os.path.dirname(at)
    top = re.match(shelf() + "/[^/]+", path)
    return top[0] if top and os.path.isdir(top[0]) else None


def history(folder):
    """The .git folder of a checkout. That of a worktree or a submodule is in the main one."""
    with suppress(OSError):
        if main := re.match(r"gitdir: (.*?/\.git)/(worktrees|modules)/", read(f"{folder}/.git")):
            return os.path.normpath(os.path.join(folder, main[1]))
    return f"{folder}/.git"


def stays_here(git):
    """Whether a repository must not leave: it is in a folder that stays, or belongs to somebody whose repositories are kept in one."""
    def owners(git):
        with suppress(OSError):
            return {o.lower() for o in re.findall(r"^\s*url\s*=.*[:/]([^/:\s]+)/[^/\s]+/?$", read(f"{git}/config"), re.M)}
        return set()

    whose = owners(git)
    return not may_go(git) or any(whose & owners(other) for f in config()["keepHere"] for depth in ("*", "*/*") for other in glob.glob(f"{os.path.expanduser(f)}/{depth}/.git"))


IS_SECRET, IS_NOT = (re.compile("|".join(map(fnmatch.translate, names))) for names in (SECRET_FILES, NOT_SECRET))


def is_secret(path):
    *folders, name = path.split("/")
    return IS_SECRET.match(name) and not IS_NOT.match(name) and not any(f in NOT_OURS for f in folders)


class Needs:
    """What has to be on the other machine for a command: folders, single files, and paths it may yet write."""

    def __init__(self, command, cwd, extra=()):
        self.folders, self.files, self.outputs = set(), set(), set()
        self.private = set()  # what it needs that must not leave
        self.asked, self.variables, self.seen = [], [], set()
        for name in extra:
            path = os.path.abspath(os.path.expanduser(name))
            if name in os.environ and not os.path.lexists(path):
                self.variables.append(name)
            elif not os.path.lexists(path) and "/" not in name:
                sys.exit(f"offload: --with {name}: no such file, folder or variable")
            elif may_go(path):
                self.asked.append(path)
                self.add(path)
            else:
                self.private.add(path)
        if not is_broad(cwd) and not may_go(cwd):
            self.private.add(cwd)
        text, places, expand = " ".join(command), [cwd], lambda word: os.path.expanduser(os.path.expandvars(word))
        for to in CD.findall(text):
            places.append(os.path.normpath(os.path.join(places[-1], expand(to.strip("'\"")))))
        for place in places:
            if not is_broad(place):
                self.named(place)
        text = CD.sub(" ", text)
        for path in self.paths(text, cwd):
            self.named(path)
        for word in set(WORD.findall(text)):
            for place in places if word.strip("/") != "." else places[-1:]:
                if os.path.lexists(path := os.path.normpath(os.path.join(place, expand(word)))):
                    self.named(path)

    def has(self, path):
        return path in self.files or within(path, self.folders | self.outputs)

    def paths(self, text, cwd):
        for start, rest in NAMED.findall(text):
            path = (HOME if start in ("~", "$HOME", "${HOME}") else os.path.dirname(cwd) if start == ".." else "") + rest
            yield os.path.normpath(path).rstrip(".")

    def named(self, path):
        """A path in the command, or in a script it runs: with its project, with the packages it is among, or by itself."""
        if path in self.seen:
            return
        self.seen.add(path)
        if self.has(path):
            self.leads_on(path)
        elif not may_go(path):
            if within(path, [HOME]) and os.path.lexists(path) and not within(path, IN_THE_IMAGE):
                self.private.add(path)
        elif (packages := re.match(r"(.*?/node_modules)(/|$)", path)) and os.path.isdir(packages[1]):
            self.add(packages[1])
        elif (whole := project(path)) and (os.path.lexists(f"{whole}/.git") or weigh(whole, LARGE) < LARGE):
            self.add(whole)
            self.leads_on(path)
        else:
            self.add(path)

    def add(self, path):
        """One file or folder, and what has to come with it. What does not exist yet, the command may be about to write."""
        if self.has(path):
            return
        if os.path.isdir(path) and not os.path.islink(path):
            self.folders = {f for f in self.folders if not within(f, [path])} | {path}
            self.files = {f for f in self.files if not within(f, [path])}
            self.leads_out(path)
        elif os.path.lexists(path):
            self.files.add(path)
            self.leads_on(path)
        else:
            while not os.path.lexists(above := os.path.dirname(path)) and may_go(above):
                path = above
            self.outputs.add(path)

    def leads_out(self, folder, depth=3):
        """What a folder needs from elsewhere: a worktree's history is in the main checkout, and its node_modules is often a link to another's."""
        with suppress(OSError), os.scandir(folder) as entries:
            for e in entries:
                if e.name == ".git":
                    if stays_here(git := history(folder)):
                        self.private.add(folder)
                    elif not self.has(git):
                        self.folders.add(git)
                elif e.name in REMADE:
                    self.leads_on(e.path)
                elif depth > 1 and e.is_dir(follow_symlinks=False):
                    self.leads_out(e.path, depth - 1)

    def leads_on(self, path):
        """What a link points to. And the files that a script names: by their whole path, or as an import from beside it."""
        with suppress(OSError, UnicodeDecodeError):
            if os.path.islink(path):
                self.named(os.path.normpath(os.path.join(os.path.dirname(path), os.readlink(path))))
            elif SCRIPT.search(path) and os.path.getsize(path) < 1 << 18 and len(self.seen) < 2000:
                text, folder = read(path), os.path.dirname(path)
                for other in self.paths(text, folder):
                    self.named(other)
                for near in IMPORTED.findall(text):
                    for end in ("", ".js", ".mjs", ".cjs", ".ts", ".json", "/index.js"):
                        if os.path.isfile(file := os.path.normpath(os.path.join(folder, near)) + end):
                            self.named(file)
                            break


def carried_env(asked=()):
    """The variables set since this container started, and the names of those that stay because they look secret."""
    base = {}
    with suppress(OSError):
        base = dict(e.split("=", 1) for e in read("/proc/1/environ").split("\0") if "=" in e)
    new = {k: v for k, v in os.environ.items() if base.get(k) != v and not OWN_NAME.match(k)}
    stay = [k for k, v in new.items() if (SECRET_NAME.search(k) or SECRET_VALUE.search(v)) and k not in asked]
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
                   "StrictHostKeyChecking": "yes", "ControlPath": f"{STATE}/%h", "BatchMode": "yes", "ConnectTimeout": "15",
                   "ServerAliveInterval": "10", "ServerAliveCountMax": "6", "LogLevel": "ERROR"}
        return ["ssh", "-F", "/dev/null", *(f"-o{k}={v}" for k, v in options.items()), *words]

    def call(self, *words, timeout=60):
        return subprocess.run(self.ssh(self.address, shlex.join(["offload", "--worker", *words])), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=timeout, check=True).stdout

    def connect(self):
        """Opens the shared connection unless one is up. By itself, so that no command's output stays tied to it."""
        with lock(f"connect-{self.address}"):
            quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
            if subprocess.run(self.ssh("-O", "check", self.address), timeout=20, **quiet).returncode:
                subprocess.run(self.ssh("-MNf", "-oControlPersist=15m", self.address), timeout=40, start_new_session=True, check=True, **quiet)

    def look(self, *folders):
        with suppress(OSError, ValueError, subprocess.SubprocessError):
            self.connect()
            self.vitals = json.loads(self.call("vitals", *folders))
            self.name = self.vitals.get("name", self.address)
        return self


def machines(folders=()):
    """The workers that answer, asked all at once. They also hear what we may send, so that no old copy of it goes just now."""
    host, _, port = config()["workers"].rpartition(":")
    if not host:
        return []
    write(f"{STATE}/known_hosts", f"offload {config()['hostKey']}\n")
    try:
        found = sorted({a[4][0] for a in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)})
    except OSError:
        return []
    all_ = [Machine(a, port) for a in found]
    asks = [threading.Thread(target=m.look, args=tuple(folders)) for m in all_]
    [t.start() for t in asks]
    [t.join() for t in asks]
    return [m for m in all_ if m.vitals]


def choose(found, paths, only=None):
    """The machine for this job: where what it works on is in use already, else one with room, the least crowded first."""
    if only and not (found := [m for m in found if m.name == only]):
        sys.exit(f"offload: {only} does not answer")
    sent, warm = running("sent"), {on for f, on in warmth().items() if f in paths}

    def order(m):
        ours, there = [j for j in sent if j["on"] == m.name], len(m.vitals["jobs"]) + m.vitals["waiting"]
        in_use = any(overlap(a, b) for j in ours for a in paths for b in j["paths"] if not (a + b).endswith("/.git"))
        room = has_room(m.vitals) and len(ours) <= there  # (more of ours than it knows of: one is still on its way)
        return not in_use, not room, 0 if room else max(there, len(ours)), not calm(m.vitals), m.name not in warm, -m.vitals["idle"]

    return min(found, key=order)


# -- sending a job, and bringing back what it changed ---------------------------------------------


@cache
def weigh(folder, enough=TOO_BIG):
    """Bytes in a folder. Stops counting when it is enough."""
    total, look = 0, [folder]
    while look and total < enough:
        with suppress(OSError), os.scandir(look.pop()) as entries:
            for e in entries:
                if e.is_dir(follow_symlinks=False):
                    look.append(e.path)
                elif e.is_file(follow_symlinks=False):
                    total += e.stat().st_size
    return total


def secrets_in(folder):
    """The files that look like secrets -> whether git keeps them: then they are in its history, which goes along anyway."""
    found, look = [], [folder] if os.path.basename(folder) not in NOT_OURS else []
    while look:
        with suppress(OSError), os.scandir(look.pop()) as entries:
            for e in entries:
                if e.is_dir(follow_symlinks=False):
                    if e.name not in NOT_OURS:
                        look.append(e.path)
                elif is_secret(e.path):
                    found.append(e.path)
    known = found and subprocess.run(["git", "--literal-pathspecs", "-C", folder, "ls-files", "-z", "--", *found], capture_output=True, text=True).stdout.split("\0")
    return {path: os.path.relpath(path, folder) in known for path in found}


def exactly(path):
    """A path as a pattern for rsync. (A backslash only counts as one where there is something to escape.)"""
    return re.sub(r"([*?\[\\])", r"\\\1", path) if re.search(r"[*?\[]", path) else path


def acceptable(paths, roots, loose):
    """Where we write what the other machine says: in what we sent, not by way of a link, never in .git. It runs other people's code, so it might say anything."""
    @cache
    def is_sent(folder):
        root = next((r for r in roots if within(folder, [r])), None)
        return root and os.path.realpath(folder) == os.path.realpath(root) + folder[len(root):]

    def is_loose(path):
        folder, name = os.path.split(path)
        return folder in loose and LOOSE.fullmatch(name) and may_go(path) and (folder == "/tmp" or not os.path.lexists(path))

    return [p for p in paths if os.path.normpath(p) == p and ".git" not in p.split("/") and (p in roots or is_sent(os.path.dirname(p)) or is_loose(p))]


class Sending:
    """One job on another machine: what it needs goes there, it runs, and what it changed comes back."""

    def __init__(self, id_, machine, command, cwd, needs, ports=()):
        self.id, self.to, self.command, self.cwd, self.needs, self.ports = id_, machine, command, cwd, needs, ports
        self.began = time.time()  # what changes here from now on is somebody else's work
        self.env, self.stay = carried_env(needs.variables)
        secrets = {p: False for p in needs.files if is_secret(p)}
        for folder in needs.folders:
            secrets.update(secrets_in(folder))
        self.loose = sorted({"/tmp", cwd})  # new files directly in these come back too
        self.asked = [p for p in needs.asked if is_secret(p)]
        self.tracked = [p for p, tracked in secrets.items() if tracked]
        self.hidden = [p for p in secrets if p not in self.asked + self.tracked]
        self.rsync = ["rsync", "-e", shlex.join(machine.ssh()), "--no-implied-dirs", "--compress", "--compress-choice=zstd", "--compress-level=1", "--timeout=90"]

    def announce(self):
        """What goes for the first time may take a moment, and what does not go may be missed."""
        new = {f: weigh(f) for f in self.needs.folders if warmth().get(f) != self.to.name}
        if big := [f for f, size in new.items() if size >= TOO_BIG]:
            sys.exit(f"offload: over {TOO_BIG >> 30} GB: {some(big)}. Work in a smaller folder and name what else it needs with --with, or run it here: --on here")
        if (size := sum(new.values())) > 50 << 20:
            say(f"first time on {self.to.name}: sending {size >> 20} MB")
        if stay := [os.path.relpath(p, self.cwd) for p in self.hidden] + self.stay:
            say(f"stayed here, they look like secrets: {some(stay)} (--with NAME sends one)")
        if not self.needs.folders | self.needs.files:
            say("nothing from here went along: name what it needs, or cd to it in the command")
        if input_waits() and not self.reads_input():
            say("its input stayed here: name it with - (as in 'cat - | …'), or give a script as offload - <<'END'")

    def push(self, others):
        """Makes the copies there the same as here. Where another job of ours is at work, only what is newer here goes, and nothing is deleted."""
        mine = self.needs.folders | self.needs.files | self.needs.outputs
        in_use = {j["id"]: {p for p in mine for q in j["paths"] if overlap(p, q)} for j in others}
        while any(in_use.get(j["id"]) for j in running("pushing")):
            time.sleep(0.2)
        shared = set().union(*in_use.values())
        self.clear = sorted(self.needs.outputs - shared)
        rules = [f"+ {exactly(p)}" for p in self.asked + self.tracked] + [f"+ {name}/**" for name in NOT_OURS] + [f"+ {p}" for p in NOT_SECRET]
        rules += [f"H {p}" for p in SECRET_FILES] + [f"P {name}/" for name in REMADE]
        sent = 0
        for paths, how in ((mine - shared, "--delete-before"), (shared, "--update")):
            if paths := sorted(paths - self.needs.outputs):
                # (the whole list at once: folder by folder, 20,000 files took 5.6 s instead of 1.6 s over a line of 200 ms)
                done = subprocess.run([*self.rsync, "-rlptR", "--no-inc-recursive", how, "--stats", *(f"--filter={r}" for r in rules), *paths, f"{self.to.address}:/"],
                                      stdin=subprocess.DEVNULL, capture_output=True, text=True)
                errors = done.stderr.strip().splitlines()
                # 24: a file went away meanwhile, as files do while people work. 23 from our end: one that we cannot read, so the command could not either.
                if done.returncode not in (0, 24) and not (done.returncode == 23 and errors and all("[sender" in e for e in errors)):
                    raise OSError(f"sending failed: {errors[0] if errors else done.returncode}")
                sent += int(re.search(r"Total bytes sent: ([\d,]+)", done.stdout)[1].replace(",", ""))
        warmth(self.needs.folders, self.to.name)
        return sent

    def go(self, sent):
        """Runs it, and brings back what it changed."""
        self.run()
        so_far = "nothing came back"
        try:
            result = self.insist(lambda: json.loads(self.to.call("result", self.id)))
            so_far = f"the command ended with {result['code']}, but not all of its files came back"
            came, went = self.pull(result)
        except OSError as e:
            say(f"lost {self.to.name} on the way: {so_far}. Run it again ({e})")
            return LOST
        say(f"{self.to.name}: {result['seconds']} s, {result['cpu']} s of CPU; sent {sent / 1e6:.1f} MB, {came} file{'s'[:came != 1]} came back"
            + (f", {went} deleted here" if went else ""))
        return result["code"]

    def run(self):
        """Runs the command there; its output goes straight to ours."""
        needs = self.needs
        job = {"id": self.id, "command": self.command, "cwd": self.cwd, "env": self.env, "serves": bool(self.ports), "folders": sorted(needs.folders), "clear": self.clear,
               "make": sorted({self.cwd} | {d for d in map(os.path.dirname, needs.outputs) if os.path.isdir(d)}),
               "watch": sorted(p for p in needs.folders | needs.files | needs.outputs if not p.endswith("/.git")), "loose": self.loose, "secrets": self.asked}
        with self.forwarded():
            ssh = subprocess.Popen(self.to.ssh(self.to.address, "offload --worker run"), stdin=subprocess.PIPE)
            ssh.stdin.write(json.dumps(job).encode() + b"\n")
            ssh.stdin.flush()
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
            while self.reads_input() and (data := os.read(0, 1 << 16)):
                pipe.write(len(data).to_bytes(4) + data)
                pipe.flush()
            pipe.write(bytes(4))
            pipe.flush()  # and stays open: closing it is how the other end learns that we are gone

    def insist(self, ask):
        """The line may have dropped during a long command. What it left waits at the other end."""
        for wait in (0, 2, 5):
            time.sleep(wait)
            try:
                self.to.connect()
                return ask()
            except (OSError, ValueError, subprocess.SubprocessError) as e:
                why = e if isinstance(e, OSError) else "it does not answer"
        raise OSError(why)

    def pull(self, result):
        """Brings back what changed there, except where somebody else changed the same file here meanwhile. What gives way is kept for a while."""
        needs, aside = self.needs, f"{STATE}/pulled/{self.id}"
        stays = {}  # node_modules and the like that exist only there
        theirs = {tuple(w) for f in glob.glob(f"{STATE}/pulled/*/written") if os.path.getmtime(f) > self.began for w in json.loads(read(f))}

        def comes_back(path):
            for made in re.finditer(rf"/({'|'.join(map(re.escape, REMADE))})(?=/|$)", path):
                if stays.setdefault(path[:made.end()], not os.path.lexists(path[:made.end()])):
                    return False
            return True

        def accepted(kind):
            return set(acceptable(filter(comes_back, result[kind]), needs.folders | needs.files | needs.outputs, self.loose))

        def is_ours(path):
            """Changed here since we sent it. Or a secret we did not send: a file of that name there is another one."""
            with suppress(OSError):
                st = os.lstat(path)
                if is_secret(path) and path not in self.tracked:
                    return True
                return st.st_ctime > self.began and not stat.S_ISDIR(st.st_mode) and theirs.isdisjoint([(path, None), (path, st.st_ctime_ns)])

        def written(done):
            """For our other jobs: that these files changed here is not somebody's edit. None: just now."""
            write(f"{aside}/written", json.dumps([(p, os.lstat(p).st_ctime_ns if done else None) for p in fetch if not done or os.path.lexists(p)]))

        def make_way(path):
            os.makedirs(os.path.dirname(aside + path), exist_ok=True)
            shutil.move(path, aside + path)

        for path in sorted(accepted("folders")):
            if os.path.lexists(path) and (os.path.islink(path) or not os.path.isdir(path)):
                make_way(path)
            os.makedirs(path, exist_ok=True)
        files, deleted = accepted("files"), accepted("deleted")
        ours = set(filter(is_ours, files | deleted))
        for path in files - ours:
            if os.path.isdir(path) and not os.path.islink(path):
                make_way(path)
            if path in needs.outputs:
                os.makedirs(os.path.dirname(path), exist_ok=True)
        fetch = sorted(p for p in files - ours if os.path.isdir(os.path.dirname(p)))
        written(False)
        if fetch:
            self.insist(lambda: self.fetch(fetch, aside))
        written(True)
        went = 0
        for path in sorted(deleted - ours, reverse=True):  # (a folder comes after what was in it)
            if os.path.isdir(path) and not os.path.islink(path):
                with suppress(OSError):  # something of ours is still in it
                    os.rmdir(path)
            elif os.path.lexists(path):
                make_way(path)
                went += 1
        forget()
        if ours:
            say(f"changed here meanwhile, so yours were kept: {some(sorted(ours))}")
        if refused := sorted(set(filter(comes_back, result["files"])) - files):
            say(f"left on {self.to.name}, as it did not go there from here: {some(refused)} (--with NAME brings it back)")
        if left := [os.path.relpath(p, self.cwd) for p, there in stays.items() if there]:
            say(f"stays on {self.to.name}, ready for the next run: {some(left)}")
        return len(fetch), went

    def fetch(self, paths, aside):
        done = subprocess.run([*self.rsync, "-lpt", "--from0", "--files-from=-", "--ignore-missing-args", "--backup", f"--backup-dir={aside}", f"{self.to.address}:/", "/"],
                              input="\0".join(p.lstrip("/") for p in paths).encode(errors="surrogateescape"), capture_output=True)
        if done.returncode not in (0, 24):
            raise OSError((done.stderr.decode(errors="replace").splitlines() or [done.returncode])[0])


def forget():
    """Drops what commands have replaced here, after some days, or sooner where it is a lot."""
    total = 0
    with suppress(OSError):  # (another job is doing the same)
        for folder in sorted(glob.glob(f"{STATE}/pulled/*"), key=os.path.getmtime, reverse=True):
            total += weigh(folder)
            if total > 2 << 30 or time.time() - os.path.getmtime(folder) > KEEP_DAYS * 86400:
                shutil.rmtree(folder, ignore_errors=True)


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


def send(found, argv, cwd, needs, ports, only):
    """Runs the command on one of these machines, and returns its exit code. None: it has not begun there, so it may run here."""
    with ExitStack() as held, ExitStack() as pushing:
        with lock("choose"):  # one at a time, or all of us would take the same machine
            to = choose(found, needs.folders | needs.outputs, only)
            others = [j for j in running("sent") if j["on"] == to.name]
            job = {"id": uuid.uuid4().hex[:12], "since": time.time(), "on": to.name, "paths": sorted(needs.folders | needs.files | needs.outputs)}
            held.enter_context(registered("sent", job))
            pushing.enter_context(registered("pushing", job))
        sending = Sending(job["id"], to, argv, cwd, needs, ports)
        sending.announce()
        try:
            sent = sending.push(others)
        except OSError as e:
            say(f"{to.name}: {e}" + (", so it runs here" if not only else ""))
            return LOST if only else None
        pushing.close()
        return sending.go(sent)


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
            say(f"runs here: {some(sorted(needs.private))} must not leave this machine, or is more than one project")
        elif found := machines(needs.folders):
            if (code := send(found, argv, cwd, needs, ports, only)) is not None:
                return code
        elif only:
            sys.exit(f"offload: {only} does not answer")
        else:
            say("no other machine answers, so it runs here")
    with turn({"id": uuid.uuid4().hex[:12], "command": argv, "folders": [], "secrets": [], "serves": bool(ports)}, here=True):
        os.nice(10)
        return run(argv, cwd, {**os.environ, "OFFLOAD": "1"})[0]


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
