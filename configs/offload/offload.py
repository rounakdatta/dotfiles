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
answers, or the command needs something that must not leave this one, it runs here (with --on, not
at all). When all are full it waits its turn.

These never leave: dot-folders of the home but for ~/.cache/scratch, the folders in keepHere
(~/.config/offload.json) and other copies of the repositories there. Nor, unless --with names them:
files that only you may read (chmod 600), and files and variables that look like secrets. What a
command replaces or deletes here is kept in ~/.cache/offload/pulled: the last 2 GB, for three days.
"""
import ctypes, fcntl, fnmatch, glob, hashlib, json, marshal, os, re, select, shlex, shutil, signal, socket, stat, subprocess, sys, termios, threading, time, uuid, zlib
from contextlib import ExitStack, contextmanager, suppress
from functools import cache

HOME = os.path.expanduser("~")
STATE = f"{HOME}/.cache/offload"
CONFIG = f"{HOME}/.config/offload.json"
MADE_THERE = f"{STATE}/made-there"
SPARE_MB = 2048  # a job starts only where this much memory is free
PATIENCE = 1200  # seconds to wait for a turn before giving up
KEEP_DAYS = 3  # how long the others keep a copy nobody uses, and this one what a command has replaced
TOO_BIG, LARGE = 3 << 30, 300 << 20  # bytes: more never goes; more goes only as far as the command names it
BUSY, LOST = 75, 76  # exit codes of our own: no room in time; the other machine, or whoever asked, went away

# Folders a tool can always make again. One that exists only on the other machine stays there.
REMADE = ("node_modules", ".venv", "venv", "target", "__pycache__", ".next", ".turbo", ".gradle", ".pytest_cache", ".mypy_cache")
NOT_OURS = ("node_modules", ".venv", "venv", "site-packages", ".git")  # a tool's own files: none of our secrets, whatever they are called
SECRET_FILES = (".env", ".env.*", ".env-*", "*.env", ".envrc", ".dev.vars", "secrets.json", "secrets.toml", "secrets.y*ml", "*.tfvars", ".npmrc", ".netrc", ".pgpass", ".git-credentials",
                "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.kdbx", "*.gpg", "id_rsa*", "id_ed25519*", "id_ecdsa*", "credentials.json", "*service-account*.json")
NOT_SECRET = ("*.example", "*.sample", "*.template", "*.pub")
IN_A_CHART = "templates/secrets.y*ml"  # Helm's: a template of a secret, not one
# What people look at or pass on. Nothing that a tool, or an agent, looks for in the folders above its project.
LOOSE = re.compile(r"[^.].*\.(png|jpe?g|webp|avif|gif|svg|pdf|mp4|webm|mov|mkv|mp3|m4a|ogg|wav|csv|tsv|txt|log|html|docx|xlsx|pptx|zip|tar|gz|tgz|stl|3mf|glb)", re.I)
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


def write(path, what):
    """In one go, so that nobody reads half of it."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with open(new := f"{path}.{os.getpid()}.new", "wb" if isinstance(what, bytes) else "w") as f:
        f.write(what)
    os.rename(new, path)


def remove(path):
    """A file, a link, or a folder with all that is in it."""
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path, ignore_errors=True)
    else:
        with suppress(OSError):
            os.unlink(path)


def label(path):
    """A name for what we note about a path."""
    return hashlib.sha1(os.fsencode(path)).hexdigest()


def older(path, seconds):
    return time.time() - os.path.getmtime(path) > seconds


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
    return {"name": os.environ.get("OFFLOAD_NAME", "here"), "host": os.uname().nodename, "cores": cores, "idle": round(cores * idle / max(all_, 1), 1), "stolen": round(100 * stolen / max(all_, 1)),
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
    """Whether one more job would find a CPU. On a worker that is so while our own do not queue for one: what its provider
    withholds says little, as that can be half of it all day, and is no more when more of us ask. Here, beside the
    cluster's control plane, it is only so while the provider gives freely."""
    return v["stolen"] < 15 and v["idle"] >= 1.5 if here else v["squeezed"] < 25


def has_room(v, here=False):
    """Whether one more job fits. The first needs only memory, or nothing would run where others keep the CPU busy."""
    jobs = [j for j in v["jobs"] if not j["serves"] or time.time() - j["since"] < 60]  # (a server is mostly idle once it is up)
    if v["memory"] < SPARE_MB or any(time.time() - j["since"] < (3 if here else 10) for j in jobs):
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
                say(f"waiting for room: {len(v['jobs'])} running and {v['waiting']} waiting, {v['memory'] / 1024:.1f} GB free, " +
                    (f"{v['stolen']}% of the CPU withheld by the provider" if here else f"short of CPU {v['squeezed']:.0f}% of the time"))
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


def unwaited():
    """Seconds of CPU of what has ended and came to us (see run). Whoever started it never waited for it, so it is in no other sum: Python's pools are like that."""
    spent = 0
    for p in filter(str.isdigit, os.listdir("/proc")):
        with suppress(OSError):
            state, parent, *rest = read(f"/proc/{p}/stat").rsplit(")", 1)[1].split()
            if state == "Z" and int(parent) == os.getpid():
                spent += sum(map(int, rest[9:13]))  # its own, and of those it did wait for
    return spent / os.sysconf("SC_CLK_TCK")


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
    return (child.returncode if child.returncode >= 0 else 128 - child.returncode), round(used.ru_utime + used.ru_stime + unwaited())


def state(st):
    """What is different about a file once somebody has written to it: the larger one is the later. Its last three, size, time and mode, go with it to another machine. A folder has none."""
    if stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode):
        return st.st_ctime_ns, st.st_ino, st.st_size, st.st_mtime_ns, st.st_mode
    return () if stat.S_ISDIR(st.st_mode) else None


def state_of(path):
    with suppress(OSError):
        return state(os.lstat(path))


def snapshot(roots, but=(".git",)):
    """Everything under the roots, except in folders of these names: path -> its state."""
    seen, look = {}, []

    def note(path, st):
        if (what := state(st)) is not None:
            seen[path] = what
            if not what:
                look.append(path)

    for root in roots:
        with suppress(OSError):
            note(root, os.lstat(root))
    while look:
        with suppress(OSError), os.scandir(look.pop()) as entries:
            for e in entries:
                if e.name not in but:
                    with suppress(OSError):
                        note(e.path, e.stat(follow_symlinks=False))
    return seen


def changes(before, roots, loose, since):
    """What has happened under the roots, and the new files loose in those other folders: a script may have made up their names. (Not a tool's temporary ones.)"""
    def is_gone(path):  # rather than in a folder that we may no longer read
        try:
            os.lstat(path)
        except (FileNotFoundError, NotADirectoryError):
            return True
        except OSError:
            return False

    after = snapshot(roots)
    # A whole project, or a file that was named: that is an accident rather than a wish.
    lost = [p for p in roots if p in before and (p not in after or (after[p] and not before[p]))]
    new = {p: now for p, now in after.items() if p not in lost}
    for folder in loose:
        with suppress(OSError), os.scandir(folder) as entries:
            for e in entries:
                with suppress(OSError):  # (temporary files come and go)
                    if e.path not in after and re.fullmatch(r"[^.].*\.\w{1,7}", e.name) and e.is_file(follow_symlinks=False) and e.stat().st_ctime > since:
                        new[e.path] = state(e.stat())
    new = {p: now for p, now in new.items() if before.get(p) != now}
    return {"new": new, "deleted": [p for p in before if p not in after and within(p, roots) and not within(p, lost) and is_gone(p)]}


# -- the other machine's side: offload --worker ... -----------------------------------------------


def worker(verb):
    given = json.loads(sys.stdin.buffer.readline())
    if verb == "vitals":  # and what is about to be sent
        stamp(given, new=False)
        print(json.dumps(vitals()))
    elif verb == "prepare":
        prepare(**given)
    elif verb == "run":
        serve(given)
    elif verb == "result":
        print(json.dumps(outcome(**given)))


def prepare(clear, gone):
    """Makes way for a job. What an earlier one left where this one will write goes, and so does what has been deleted at home since it came here. (Or after one: what was lent to it goes.)"""
    for path in clear:
        remove(path)
    for path, what in sorted(gone.items(), reverse=True):  # (a folder comes after what was in it)
        with suppress(OSError, TypeError):
            if not what:
                os.rmdir(path)
            elif [*state(os.lstat(path))[2:]] == what[2:]:  # (else a command has made something else of it)
                os.unlink(path)


def serve(job):
    """Runs one job for another machine. Our stdin carries the command's input and is its lifeline: when it closes, whoever asked is gone."""
    def cut(wait=0):
        """Whether that line is closed, or waits until it is."""
        line = select.poll()
        line.register(0, select.POLLHUP | select.POLLRDHUP)
        return line.poll(wait)

    def started(child):
        threading.Thread(target=lambda: cut(None) and end_all(), daemon=True).start()
        threading.Thread(target=feed, args=[child.stdin], daemon=True).start()

    def feed(pipe):
        with suppress(OSError, ValueError):
            while size := int.from_bytes(sys.stdin.buffer.read(4)):
                pipe.write(sys.stdin.buffer.read(size))
                pipe.flush()
        pipe.close()

    for folder in job["make"]:
        with suppress(OSError):  # another job has put a file there
            os.makedirs(folder, exist_ok=True)
    stamp(job["paths"])
    watch = [p for p in job["paths"] if not p.endswith("/.git")]
    with suppress(OSError), open("/proc/self/oom_score_adj", "w") as f:
        f.write("1000")  # short of memory, the kernel ends the job, not the machine's way in
    result = {"code": BUSY, "seconds": 0, "cpu": 0, "began": time.time(), "new": {}, "deleted": []}
    try:
        with turn({k: job[k] for k in ("id", "command", "paths", "lent", "serves")}, gone=cut):
            before, began = snapshot(watch), time.time()
            code, cpu = run(job["command"], job["cwd"], {**os.environ, **job["env"], "OFFLOAD": "1"}, started)
            seconds = round(time.time() - began)
            result = {"code": code, "seconds": seconds, "cpu": cpu, "began": began, **changes(before, watch, job["loose"], began)}
    finally:
        if cut():  # nobody is left who would take these back
            for path in set(job["lent"]).difference(*(j["lent"] for j in running("jobs") + running("waiting"))):
                remove(path)
        write(f"{STATE}/results/{job['id']}", json.dumps(result))
    stamp(job["paths"])
    tidy()
    sys.stdout.flush()
    os._exit(0)  # (the feeding thread still waits on stdin)


def copies():
    """What others have sent here -> the mark that tells when it was last in use."""
    found = {}
    for mark in glob.glob(f"{STATE}/copies/*"):
        with suppress(ValueError):  # half written, when the disk was full
            found[json.loads(read(mark))] = mark
    return found


def outcome(id_, stopped):
    """How a job went, and its files as they are by now. Not those that one which ended before it has told of, unless that one was stopped and has not taken them home."""
    own, told = f"{STATE}/results/{id_}", {}
    result, ended = json.loads(read(own)), os.path.getmtime(own)
    for path in glob.glob(f"{STATE}/results/*"):
        with suppress(OSError, ValueError):
            if os.path.basename(path) not in stopped and result["began"] < os.path.getmtime(path) < ended:
                for p, what in json.loads(read(path))["new"].items():
                    told[p] = max(what, told.get(p, what))
    return {**result, "new": {p: now for p in result["new"] if (now := state_of(p)) is not None and [*now] != told.get(p)},
            "deleted": [p for p in {*result["deleted"], *told} if not os.path.lexists(p)]}


def stamp(paths, new=True):
    """Notes that these are in use just now, and with them every older copy that they are in, or around."""
    with lock("copies"):
        for copy, mark in copies().items():
            if any(overlap(copy, p) for p in paths):
                os.utime(mark)
        for path in paths if new else ():
            write(f"{STATE}/copies/{label(path)}", json.dumps(path))


def tidy():
    """Drops the copies nobody has used for some days, or for an hour while the disk is short. Not one that is in, or around, something in use."""
    old = []
    with lock("copies"):
        marks = copies()
        busy = [p for j in running("jobs") + running("waiting") for p in j["paths"]] + [p for p, m in marks.items() if not older(m, 3600)]
        for path, mark in marks.items():
            if older(mark, 3600 if shutil.disk_usage(HOME).free < 20 << 30 else KEEP_DAYS * 86400) and not any(overlap(path, p) for p in busy):
                os.unlink(mark)
                with suppress(OSError):  # out of the way first: a new copy must not meet one that is half gone
                    os.rename(path, f"{path}.{os.getpid()}.old")
                    old.append(f"{path}.{os.getpid()}.old")
    for path in old:
        remove(path)
    for result in glob.glob(f"{STATE}/results/*"):
        with suppress(OSError):
            if older(result, 86400):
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


@cache
def owners(git):
    """Whose repositories a checkout fetches from and pushes to."""
    with suppress(OSError):
        return {o.lower() for o in re.findall(r"^\s*url\s*=.*[:/]([^/:\s]+)/[^/\s]+/?$", read(f"{git}/config"), re.M)}
    return set()


@cache
def kept_owners():
    """Whose repositories are in the folders that stay here. And those folders themselves, for what was cloned from one."""
    folders = [os.path.expanduser(f) for f in config()["keepHere"]]
    return {os.path.basename(f).lower() for f in folders}.union(*(owners(git) for f in folders for depth in ("*", "*/*") for git in glob.glob(f"{f}/{depth}/.git")))


def stays_here(git):
    """Whether a repository must not leave: it is in a folder that stays, or belongs to somebody whose repositories are kept in one."""
    return not may_go(git) or bool(owners(git) & kept_owners())


@cache
def tree(path):
    """Everything in a folder as it is now, its history too: path -> its state. Or one file's."""
    return snapshot([path], but=())


IS_SECRET, IS_NOT = (re.compile("|".join(map(fnmatch.translate, names))) for names in (SECRET_FILES, NOT_SECRET))


@cache
def looks_secret(name):
    return bool(IS_SECRET.match(name)) and not IS_NOT.match(name)


def is_secret(path, what=None):
    """By its name, or by that of a folder it is in. Or by its state: only its owner may read it, and somebody has seen to that."""
    names = path.split("/")
    if fnmatch.fnmatchcase("/".join(names[-2:]), IN_A_CHART):
        names.pop()
    for name in names:
        if name in NOT_OURS or looks_secret(name):
            return name not in NOT_OURS
    return bool(what) and not what[4] & 0o077


class Needs:
    """What has to be on the other machine for a command: folders, single files, and paths it may yet write."""

    def __init__(self, command, cwd, extra=()):
        self.command, self.cwd, self.extra = command, cwd, extra
        self.began = time.time()  # what changes here from now on is somebody else's work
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

    def all(self):
        return self.folders | self.files | self.outputs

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
        if not may_go(path):
            if (within(path, [HOME]) or path.startswith("/tmp/claude-") and not is_broad(path)) and os.path.lexists(path) and not within(path, IN_THE_IMAGE):
                self.private.add(path)
        elif self.has(path):
            self.leads_on(path)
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

    def leads_out(self, folder):
        """What a folder needs from elsewhere: a worktree's history is in the main checkout, and its node_modules is often a link to another's."""
        for path, what in tree(folder).items():
            above, name = path.rsplit("/", 1)
            if name == ".git":
                if stays_here(git := history(above)):
                    self.private.add(above)
                elif not self.has(git):
                    self.folders.add(git)
            elif name in REMADE and what:
                self.leads_on(path)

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
        self.address, self.port, self.vitals = address, port, None
        self.name = self.host = address  # (the host is this very container: after a restart of its pod it is another, and empty)

    def ssh(self, *words):
        c = config()
        options = {"Port": self.port, "IdentityFile": os.path.expanduser(c["key"]), "IdentitiesOnly": "yes",
                   "HostKeyAlias": "offload", "UserKnownHostsFile": f"{STATE}/known_hosts", "GlobalKnownHostsFile": "/dev/null",
                   "StrictHostKeyChecking": "yes", "ControlPath": f"{STATE}/%h", "BatchMode": "yes", "ConnectTimeout": "15",
                   "ServerAliveInterval": "10", "ServerAliveCountMax": "6", "LogLevel": "ERROR"}
        return ["ssh", "-F", "/dev/null", *(f"-o{k}={v}" for k, v in options.items()), *words]

    def call(self, verb, given=None):
        with suppress(subprocess.TimeoutExpired):
            done = subprocess.run(self.ssh(self.address, f"offload --worker {verb}"), input=json.dumps(given) + "\n", capture_output=True, text=True, timeout=60)
            if not done.returncode:
                return done.stdout
        raise OSError("it does not answer")

    def connect(self):
        """Opens the shared connection unless one is up. By itself, so that no command's output stays tied to it."""
        with lock(f"connect-{self.address}"):
            quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
            if subprocess.run(self.ssh("-O", "check", self.address), timeout=20, **quiet).returncode:
                subprocess.run(self.ssh("-MNf", "-oControlPersist=15m", self.address), timeout=40, start_new_session=True, check=True, **quiet)

    def look(self, paths):
        with suppress(OSError, ValueError, subprocess.SubprocessError):
            self.connect()
            found = json.loads(self.call("vitals", paths))
            self.name, self.host, self.vitals = found["name"], label(found["host"]), found

    def note(self, name):
        """Where we keep how something is there, as far as we know."""
        return f"{STATE}/last/{self.host}-{label(name)}"

    def known(self, since):
        """What has gone there or come from there since then: path -> its state here, or one that nothing here has."""
        known = {}
        for note in glob.glob(f"{STATE}/last/{self.host}-*"):
            with suppress(OSError):
                for path, what in load(note).items() if os.path.getmtime(note) > since else ():
                    known[path] = max(what, known.get(path, what))
        return {path: what for path, (_, what) in known.items()}


def machines(paths=()):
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
    asks = [threading.Thread(target=m.look, args=[sorted(paths)]) for m in all_]
    [t.start() for t in asks]
    [t.join() for t in asks]
    return [m for m in all_ if m.vitals]


def choose(found, paths, only=None):
    """The machine for this job: where what it works on is in use already, else one with room, the least crowded first."""
    if only and not (found := [m for m in found if m.name == only]):
        sys.exit(f"offload: {only} does not answer")
    sent, warm = running("sent"), {on for f, on in warmth().items() if f in paths}

    def order(m):
        ours, there = [j for j in sent if j["on"] == m.host], len(m.vitals["jobs"]) + m.vitals["waiting"]
        in_use = any(overlap(a, b) for j in ours for a in paths for b in j["paths"] if not (a + b).endswith("/.git"))
        room = has_room(m.vitals) and len(ours) <= there  # (more of ours than it knows of: one is still on its way)
        return not in_use, not room, 0 if room else max(there, len(ours)), not calm(m.vitals), m.host not in warm, -m.vitals["idle"]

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
    """The files that are private or look like secrets -> whether git keeps them: then they are in its history, which goes along anyway."""
    found = [path for path, what in tree(folder).items() if what and is_secret(path, what)]
    known = {os.path.join(folder, name) for name in found and subprocess.run(["git", "-C", folder, "ls-files", "-z"], capture_output=True, text=True).stdout.split("\0")}
    return {path: path in known for path in found}


def save(note, states, older={}):
    """Notes how things are just now, on top of an older note."""
    now = time.time()
    write(note, zlib.compress(marshal.dumps(older | {path: (now, what) for path, what in states.items()}), 1))


def load(note):
    with suppress(OSError, ValueError, EOFError, TypeError, zlib.error), open(note, "rb") as f:
        return marshal.loads(zlib.decompress(f.read()))
    return {}


def exactly(path):
    """A path as a pattern for rsync. (A backslash only counts as one where there is something to escape.)"""
    return re.sub(r"([*?\[\\])", r"\\\1", path) if re.search(r"[*?\[]", path) else path


def acceptable(files, roots, loose, came):
    """Tells where we write what the other machine says: in what we sent, not by way of a link, never in .git. It runs other people's code, so it might say anything."""
    @cache
    def is_sent(folder):
        """Nor by way of one of these files: it may turn out to be a link."""
        above = os.path.dirname(folder)
        return folder not in files and not os.path.islink(folder) and (folder in roots or (above != folder and is_sent(above)))

    def is_root(path):
        return path in roots and not (path in files and os.path.isdir(path))

    def is_loose(path):
        """New here, or still as it once came from there: what this machine has made is not theirs to replace."""
        folder, name = os.path.split(path)
        return folder in loose and LOOSE.fullmatch(name) and may_go(path) and (not os.path.lexists(path) or path in came and came[path][1] == state_of(path))

    return lambda p: os.path.normpath(p) == p and "\0" not in p and ".git" not in p.split("/") and bool(is_root(p) or is_sent(os.path.dirname(p)) or is_loose(p))


class Sending:
    """One job on another machine: what it needs goes there, it runs, and what it changed comes back."""

    def __init__(self, id_, machine, needs, ports=()):
        self.id, self.to, self.needs, self.ports, self.command, self.cwd = id_, machine, needs, ports, needs.command, needs.cwd
        self.mark = f"{STATE}/unfinished/{machine.host}-"  # and its id: there from when a job is sent until its files are here
        self.env, self.stay = carried_env(needs.variables)
        self.loose = sorted({"/tmp", self.cwd, *map(os.path.dirname, needs.outputs)})  # new files directly in these come back too
        private, made = {p: False for p in needs.files if is_secret(p, state_of(p))}, load(MADE_THERE)
        for folder in needs.folders:
            private.update(secrets_in(folder))
        known = {p for p, tracked in private.items() if tracked or p in made and made[p][1] == state_of(p)}  # no news over there
        secrets = [p for p in needs.asked if is_secret(p)]  # each goes with all that is in it
        parts = secrets + [p for p in needs.asked if project(p) != p]  # of a project: each goes with what is private in it, but for secrets
        self.lent = {p for p in private.keys() - known if within(p, secrets if is_secret(p) else parts)}  # for this job only: removed there when it has ended
        self.hidden = private.keys() - known - self.lent
        self.shown = private.keys() - self.hidden

    def announce(self):
        """What goes for the first time may take a moment, and what does not go may be missed."""
        new = {f: weigh(f) for f in self.needs.folders if warmth().get(f) != self.to.host}
        if big := [f for f, size in new.items() if size >= TOO_BIG]:
            sys.exit(f"offload: over {TOO_BIG >> 30} GB: {some(big)}. Work in a smaller folder and name what else it needs with --with, or run it here: --on here")
        if (size := sum(new.values())) > 50 << 20:
            say(f"first time on {self.to.name}: sending {size >> 20} MB")
        if stay := [os.path.relpath(p, self.cwd) for p in sorted(self.hidden)] + self.stay:
            say(f"stayed here, private or secret by the look of it: {some(stay)} (--with NAME sends one)")
        if not self.needs.folders | self.needs.files:
            say("nothing from here went along: name what it needs, or cd to it in the command")
        if input_waits() and not self.reads_input():
            say("its input stayed here: name it with - (as in 'cat - | …'), or give a script as offload - <<'END'")

    def rsync(self, *args, names=(), rules=()):
        """Copies files between here and there: all of its arguments but for these rules, or just those names. Returns what it could not read."""
        # (that window: times are the same to the nanosecond, or two edits within a second pass for one)
        command = ["rsync", "-e", shlex.join(self.to.ssh()), "-lptR", "--no-implied-dirs", "--modify-window=-1", "--compress", "--compress-choice=zstd", "--compress-level=1", "--timeout=90",
                   "--from0", "--files-from=-" if names else "--filter=merge -", *args]
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd="/") as rsync:
            try:
                _, errors = rsync.communicate(b"\0".join(map(os.fsencode, [p[1:] for p in names] or rules)), timeout=900)
            except subprocess.TimeoutExpired:
                raise OSError("it takes no files") from None
            finally:
                rsync.terminate()  # when we are being stopped: it takes its half-written file with it
        errors = [e for e in errors.decode(errors="replace").splitlines() if not re.match("rsync error:|file has vanished:|.*Broken pipe", e)]  # (its summary, and how it ended)
        # 24: a file went away meanwhile, as files do while people work. 23 from the end that sends: one that it cannot read.
        if rsync.returncode not in (0, 24) and not (rsync.returncode == 23 and errors and all("[sender" in e for e in errors)):
            raise OSError(errors[0] if errors else f"rsync ended with {rsync.returncode}")
        return [e for e in errors if "[sender" in e]

    def remember(self, came):
        """Takes a note of what a job has made: for the jobs that run beside us, and for the next ones in these folders. And of what we would later take for somebody's own."""
        save(self.to.note(self.id), came)
        if odd := {p: what for p, what in came.items() if what and p not in self.lent and (is_secret(p, what) or not within(p, self.needs.all()))}:
            with lock("made-there"):
                save(MADE_THERE, odd, {p: noted for p, noted in load(MADE_THERE).items() if noted[1] == state_of(p)})
        for root in self.needs.all():
            if below := {p: what for p, what in came.items() if within(p, [root])}:
                save(note := self.to.note(root), below, load(note))

    def lent_to_us_alone(self):
        return self.lent.difference(*(j["paths"] for j in running("lent") if j["id"] != self.id and j["on"] == self.to.host))

    def take_back(self):
        """What was lent for this job goes from there, however it has ended."""
        with lock(f"lent-{self.to.host}"), suppress(OSError):  # (else the next job in the project does it)
            if over := self.lent_to_us_alone():
                self.to.call("prepare", {"clear": sorted(over), "gone": {}})

    def stopped(self):
        """Jobs that were stopped before their files were here: id -> the folders and files each had there."""
        living, found = {j["id"] for j in running("sent")}, {}
        for mark in glob.glob(f"{STATE}/unfinished/{self.to.host}-*"):
            if (id_ := mark.rsplit("-", 1)[1]) not in living:
                with suppress(OSError):  # (another job has just seen to it)
                    found[id_] = json.loads(read(mark))
        return found

    def push(self, others):
        """Makes the copies there the same as here. Where another job of ours is at work, only what somebody has changed here since then goes there: the rest is its business."""
        needs, mine = self.needs, self.needs.all()
        beside = {j["id"]: [q for q in j["paths"] if any(overlap(p, q) for p in mine)] for j in others}
        at_work = [j for j in running("sent") if beside.get(j["id"])]
        shared = {p for p in mine if any(overlap(p, q) for j in at_work for q in beside[j["id"]])}
        now = {p: {q: what for q, what in tree(p).items() if q not in self.hidden} for p in needs.folders | needs.files}
        self.went = {p: what for below in now.values() for p, what in below.items()}
        here = {p: what for q in shared & now.keys() for p, what in now[q].items()}
        there = self.to.known(min(j["since"] for j in at_work)) if at_work else {}
        lent = self.lent_to_us_alone()
        news = {p for p, what in here.items() if there.get(p) != what or p in lent}  # (those went from there with the last job that had them)
        for p in list(news):  # and the folders above: a job may have put a file in the place of one
            while (p := os.path.dirname(p)) in here and p not in news:
                news.add(p)
        before = {p: what for q in mine for p, (_, what) in load(self.to.note(q)).items()} | there
        gone = {p: what for p, what in before.items() if within(p, shared) and p not in here and not os.path.lexists(p)}
        alike = {p for p, what in self.went.items() if before.get(p, what) != what and before[p][2:4] == what[2:4]}
        if (clear := sorted(needs.outputs - shared)) or gone:
            self.to.call("prepare", {"clear": clear, "gone": gone})
        to = f"{self.to.address}:/"
        if alone := sorted(now.keys() - shared):
            # (the whole list at once: folder by folder, 20,000 files took 5.6 s instead of 1.6 s over a line of 200 ms)
            # The first rule that fits a path counts, for a folder too. (Names come last: they are for what has come since we looked.)
            named = {"/".join(parts[:n + 1]) for parts in (p.split("/") for p in self.shown) for n, name in enumerate(parts) if looks_secret(name)}
            unnamed = {p for p in self.hidden if not is_secret(p)}
            rules = [("+", map(exactly, named)), ("H", map(exactly, unnamed)), ("+", [f"{name}/**" for name in NOT_OURS]), ("+", [*NOT_SECRET, IN_A_CHART]), ("H", SECRET_FILES), ("P", [f"{name}/" for name in REMADE])]
            self.rsync("-r", "--no-inc-recursive", "--delete-before", *alone, to, rules=[f"{what} {p}" for what, patterns in rules for p in patterns])
        if news:
            self.rsync("--force", "/", to, names=sorted(news))
        if alike:  # another file than the one that went there, but as long and as old (npm gives all of its files one date): rsync has taken it for the same
            self.rsync("--checksum", "/", to, names=sorted(alike))
        for path, what in now.items():
            save(self.to.note(path), what)
        warmth(needs.folders, self.to.host)
        for id_, paths in self.stopped().items():
            if all(within(p, mine - shared) for p in paths):  # (what it did is undone now)
                remove(self.mark + id_)
        write(self.mark + self.id, json.dumps(sorted(mine)))

    def finish(self):
        """Brings back what it changed, and says how it went."""
        so_far, mine = "nothing came back", self.needs.all()
        try:
            stopped = {id_: paths for id_, paths in self.stopped().items() if any(overlap(p, q) for p in mine for q in paths)}
            ask = lambda id_: json.loads(self.to.call("result", {"id_": id_, "stopped": [*stopped]}))
            result, done = self.insist(lambda: ask(self.id)), [self.id]
            for id_, paths in stopped.items():  # what those have done comes with ours: it would have stayed here, too
                with suppress(OSError):  # (one is still ending)
                    left = ask(id_)
                    news = {p: what for p, what in left["new"].items() if within(p, mine) and (p not in self.went or [*self.went[p][2:]] != what[2:])}
                    result["new"] = news | result["new"]
                    result["deleted"] += left["deleted"]
                    done += [id_] * all(within(p, mine) for p in paths)
            so_far = f"the command ended with {result['code']}, but not all of its files came back"
            came, removed = self.pull(result)
            for id_ in done:
                remove(self.mark + id_)
        except OSError as e:
            say(f"lost {self.to.name} on the way: {so_far}. Run it again ({e})")
            return LOST
        say(f"{self.to.name}: {result['seconds']} s, {result['cpu']} s of CPU, {came} file{'s'[:came != 1]} came back" + (f", {removed} deleted here" if removed else ""))
        return result["code"]

    def run(self):
        """Runs the command there; its output goes straight to ours."""
        outputs = self.needs.outputs
        job = {"id": self.id, "command": self.command, "cwd": self.cwd, "env": self.env, "serves": bool(self.ports), "paths": sorted(self.needs.all()),
               "make": sorted({self.cwd} | {d for d in map(os.path.dirname, outputs) if os.path.isdir(d)}), "loose": self.loose, "lent": sorted(self.lent)}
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
        return any(re.search(r"(?<![^\s;|&(<])(-|/dev/stdin)(?![^\s;|&)>])", part) for part in self.command)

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
        needs, new, aside = self.needs, result["new"], f"{STATE}/pulled/{self.id}"
        stays = {}  # node_modules and the like that exist only there
        known = self.to.known(needs.began)

        def is_known(path):
            """Whether this is as another job took it there: that is no work of this one, and may be gone from here by now."""
            return known.get(path) is not None and known[path] != self.went.get(path) and [*known[path][2:]] == new[path][2:]

        def comes_back(path):
            for made in re.finditer(rf"/({'|'.join(map(re.escape, REMADE))})(?=/|$)", path):
                if stays.setdefault(path[:made.end()], not os.path.lexists(path[:made.end()])):
                    return False
            return True

        def is_ours(path):
            """Changed here since we began, and not by a job. Or it stayed here: a file of that name there is another one."""
            if new.get(path) and os.path.isdir(path) and not os.path.islink(path):  # a folder in the place of their file, with something of ours in it
                return any(is_ours(p) for p, what in snapshot([path]).items() if what)
            with suppress(OSError):
                st = os.lstat(path)
                return path in self.hidden or (st.st_ctime > needs.began and state(st) not in ((), known.get(path, ())))

        def make_way(path):
            os.makedirs(os.path.dirname(aside + path), exist_ok=True)
            shutil.move(path, aside + path)

        made = sorted(p for p in new if not is_known(p) and comes_back(p))
        accepted = acceptable({p for p in new if new[p]}, needs.all(), self.loose, load(MADE_THERE))
        folders, ours = set(), set()
        for path in made:  # the folders first, from the top: one may take the place of a link, and only then is there a way into it
            if not new[path] and accepted(path):
                if is_ours(path):
                    ours.add(path)
                    continue
                if os.path.lexists(path) and (os.path.islink(path) or not os.path.isdir(path)):
                    make_way(path)
                with suppress(OSError):  # something of ours is where a folder above it should be
                    os.makedirs(path, exist_ok=True)
                folders.add(path)
        files = {p for p in made if new[p] and accepted(p)}
        deleted = {p for p in result["deleted"] if comes_back(p) and within(p, needs.all()) and accepted(p) and p not in self.hidden | self.lent}  # (what was lent may just have been taken back)
        ours |= set(filter(is_ours, files | deleted))
        for path in files - ours:
            if os.path.isdir(path) and not os.path.islink(path):
                make_way(path)
            with suppress(OSError):
                os.makedirs(os.path.dirname(path), exist_ok=True)
        fetch, unread, removed = sorted(p for p in files - ours if os.path.isdir(os.path.dirname(p))), (), 0
        if fetch:  # (by their contents: a build may give every file the same time)
            again = iter(("", ".2", ".3"))  # (ours gives way to the first try, and a second one must not put that in the place of ours)
            unread = self.insist(lambda: self.rsync("--checksum", "--ignore-missing-args", "--backup", f"--backup-dir={aside}{next(again)}", f"{self.to.address}:/", "/", names=fetch))
        if folders or files:  # (where we have kept ours, or it is gone again, what is there is another one)
            there = {p: (0, 0, *new[p][2:]) for p in files}
            self.remember(dict.fromkeys(folders, ()) | there | {p: now for p in fetch if (now := state_of(p))})
        for path in sorted(deleted - ours, reverse=True):  # (a folder comes after what was in it)
            if os.path.isdir(path) and not os.path.islink(path):
                with suppress(OSError):  # something of ours is still in it
                    os.rmdir(path)
            elif os.path.lexists(path):
                make_way(path)
                removed += 1
        forget(aside)
        if ours:
            say(f"private, or changed here meanwhile, so yours were kept: {some(sorted(ours))}")
        if unread:
            say(f"could not be read on {self.to.name}: {some(unread)}")
        if refused := sorted({p for p in made if new[p]} - ours - set(fetch)):
            say(f"left on {self.to.name}, as it did not go there from here: {some(refused)} (--with NAME brings it back)")
        if left := [os.path.relpath(p, self.cwd) for p, there in stays.items() if there]:
            say(f"stays on {self.to.name}, ready for the next run: {some(left)}")
        return len(fetch), removed


def forget(newest):
    """Drops what commands have replaced here, after some days, or sooner where it is a lot. And old notes of what we sent."""
    total, keep = weigh(newest), KEEP_DAYS * 86400
    with suppress(OSError):  # (another job is doing the same)
        for folder in sorted(glob.glob(f"{STATE}/pulled/*"), key=os.path.getmtime, reverse=True):
            if not folder.startswith(newest):  # (its second and third try have folders of their own)
                total += weigh(folder)
                if total > 2 << 30 or older(folder, keep):
                    remove(folder)
        for kind, days in (("last", 10 * KEEP_DAYS), ("unfinished", KEEP_DAYS)):  # (what we know of a copy must outlive it)
            for note in glob.glob(f"{STATE}/{kind}/*"):
                if older(note, days * 86400):
                    remove(note)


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


def in_turn(job):
    """Waits for those before us. Files go and come one job at a time where two have some in common: each builds on what the last one has noted."""
    tell_at = time.time() + 6
    while any(j["since"] < job["since"] and any(overlap(p, q) for p in job["paths"] for q in j["paths"]) for j in running("moving")):
        if time.time() > tell_at:
            say("waiting until the files of another command in this project have come or gone")
            tell_at = float("inf")
        time.sleep(0.2)


def send(found, needs, ports, only):
    """Runs the command on one of these machines, and returns its exit code. None: it has not begun there, so it may run here."""
    with ExitStack() as moving, ExitStack() as held:  # (the turn goes last: whoever comes next finds nothing half done)
        with lock("choose"):  # one at a time, or all of us would take the same machine
            to = choose(found, needs.folders | needs.outputs, only)
            others = [j for j in running("sent") if j["on"] == to.host]
            job = {"id": uuid.uuid4().hex[:12], "since": time.time(), "on": to.host, "paths": sorted(needs.all())}
            held.enter_context(registered("sent", job))
            moving.enter_context(registered("moving", job))
        in_turn(job)
        tree.cache_clear()  # (much may have changed since we looked)
        if stays := Needs(needs.command, needs.cwd, needs.extra).private:
            say(f"{some(sorted(stays))} must not leave this machine" + (", so it runs here" if not only else ""))
            return LOST if only else None
        sending = Sending(job["id"], to, needs, ports)
        if sending.lent:
            held.callback(sending.take_back)  # (once we are off the register: whoever comes meanwhile sends its own)
            with lock(f"lent-{to.host}"):  # (not while somebody takes the same back)
                held.enter_context(registered("lent", {**job, "paths": sorted(sending.lent)}))
        sending.announce()
        try:
            sending.push(others)
        except OSError as e:
            say(f"{to.name}: {e}" + (", so it runs here" if not only else ""))
            return LOST if only else None
        moving.close()
        sending.run()
        with lock("choose"):
            moving.enter_context(registered("moving", job := {**job, "since": time.time()}))
        in_turn(job)
        return sending.finish()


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
            why = f"{some(sorted(needs.private))} must not leave this machine, or is more than one project"
            if only:
                sys.exit(f"offload: {why}")
            say(f"runs here: {why}")
        elif found := machines(needs.all()):
            if (code := send(found, needs, ports, only)) is not None:
                return code
        elif only:
            sys.exit(f"offload: {only} does not answer")
        else:
            say("no other machine answers, so it runs here")
    with turn({"id": uuid.uuid4().hex[:12], "command": argv, "paths": [], "lent": [], "serves": bool(ports)}, here=True):
        os.nice(10)
        return run(argv, cwd, {**os.environ, "OFFLOAD": "1"})[0]


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
