"""What the next work computer needs to go on where this one stopped: what it is signed in to, and Paseo's identity and chats.

Every few minutes home looks which of FILES changed there, and keeps them (KEPT, for me alone). Nothing at home uses them.
A machine that home has not met gets them all, and its Paseo starts anew with them: to the apps it is the same computer.
Its work and what was said in its chats come after that, from spare.py's copy.

Met or not: every machine has a number (spare.machine). One with another number that has chats already is not new, whatever
became of its number: nothing there is written over.
"""
import contextlib, fnmatch, gzip, io, json, os, re, shlex, tarfile, tempfile, time

HOME = os.path.expanduser("~")
KEPT = f"{HOME}/.local/share/lend/moving"
ACCOUNTS = ".local/share/seamless-claude-accounts"
FILES = (
    # what it is signed in to
    ".config/gh/hosts.yml", ".aws/config", ".aws/sso/cache/*.json", ".azure/*.json", ".azure/clouds.config", ".azure/config",
    ".config/gcloud/active_config", ".config/gcloud/*.db", ".config/gcloud/application_default_credentials.json", ".config/gcloud/configurations/*",
    ".kube/config", ".mic/*", ".config/aha/config.yaml", ".config/fleet/config.yaml",
    ".claude.json", ".claude/.credentials.json", ".claude-*/.credentials.json", ".claude-*/.claude.json", ".codex/auth.json",
    f"{ACCOUNTS}/*.json", f"{ACCOUNTS}/profiles/*/keys/*/api-key", f"{ACCOUNTS}/profiles/*/keys/*/auth.json", f"{ACCOUNTS}/profiles/*/codex/auth.json",
    # Paseo: who it is, its chats, what its plugins keep
    ".paseo/server-id", ".paseo/daemon-keypair.json", ".paseo/cli-client-id", ".paseo/push-tokens.json", ".paseo/projects/*.json", ".paseo/agents/*/*.json",
    ".paseo/plugin-settings/*/*", ".paseo/plugin-data/*/*",
)
DATABASE = ".paseo/paseo.db"  # (what was said, as the app shows it: open all the time, so a copy is made of it there)
LARGEST = 32 << 20  # bytes of a file
MOST = 20_000, 1 << 30  # files, and bytes of all of them; and the same bytes again for the packed database
GONE = 86400  # one that is gone there for so long isn't given any more, and after 30 of these goes here too

# (there: its number and how many chats it has, then each file with its size and time. `ln`: spare.machine may be at it as well)
LOOK = """cd && mkdir -p .local/share/lend && m=.local/share/lend/machine || exit 1
[ -s $m ] || { od -An -tx1 -N16 /dev/urandom | tr -d ' \\n' > $m.$$; ln $m.$$ $m; rm -f $m.$$; } 2> /dev/null
echo "$(cat $m) $([ -e .local/share/lend/arriving ] && echo 0 || find .paseo/agents -name '*.json' 2> /dev/null | wc -l)"
for f in PATTERNS; do [ ! -f "$f" ] || [ -L "$f" ] || printf '%s\\n' "$f"; done | tr '\\n' '\\0' | xargs -0r stat -c '%s %.9Y %n' --
[ ! -f DATABASE ] || echo "$(stat -c '%s %.9Y' DATABASE) DATABASE $(stat -c '%s %.9Y' DATABASE-wal 2> /dev/null)"
echo all""".replace("PATTERNS", " ".join(FILES)).replace("DATABASE", DATABASE)

COPY = f"""cd && mkdir -p .cache/lend && exec python3 -c 'import gzip, shutil, sqlite3, sys, tempfile
with tempfile.TemporaryDirectory(dir=".cache/lend") as d:
    a, b = sqlite3.connect("file:{DATABASE}?mode=ro", uri=True), sqlite3.connect(f"{{d}}/db")
    with b:
        a.backup(b)
    b.close()
    with gzip.GzipFile(fileobj=sys.stdout.buffer, mode="wb", compresslevel=1) as out:
        shutil.copyfileobj(open(f"{{d}}/db", "rb"), out, 1 << 20)'"""

# (there: all of it is there before anything changes. Paseo is halted meanwhile, so that it writes nothing over it, and never wakes up:
#  the container ends with it and starts again. Only files go over it, no folders: the home itself is root's. Only where there is a door for home, which is how a work computer looks: this must never
#  stop the Paseo of any other)
GIVE = f"""cd && umask 077 && mkdir -p .cache/lend && d=$(mktemp -d .cache/lend/next.XXXXXX) || exit 1
trap 'rm -rf "$d"' EXIT
its() {{ [ ! -f .local/state/door/sshd_config ] || pkill "$@"; }}
tar -C "$d" -xf - && [ "$(cat "$d/.whole")" = whole ] || {{ echo "only a part of it came" >&2; exit 1; }}
rm "$d/.whole"; mkdir -p .local/share/lend && : > .local/share/lend/arriving || exit 1  # (until all of it is in its place, this is a new machine)
[ ! -f "$d/{DATABASE}.gz" ] || gunzip "$d/{DATABASE}.gz" || exit 1
its -STOP -f '^Paseo (Supervisor|Daemon)'
(cd "$d" && find . -type f -print0 | tar --null --no-recursion -T - -cf -) | tar -xf - || {{ its -CONT -f '^Paseo (Supervisor|Daemon)'; exit 1; }}
[ ! -f "$d/{DATABASE}" ] || rm -f {DATABASE}-wal {DATABASE}-shm
rm -rf "$d" .local/share/lend/arriving; echo given
its -KILL -f '^Paseo (Supervisor|Daemon)'; its -TERM -x tini; :"""


def fits(name):
    """Is it one of FILES? (The names come from there.)"""
    parts = name.split("/")
    return not {"", ".", ".."} & set(parts) and re.fullmatch(r"[^\0-\x1f\x7f]{1,300}", name) and any(
        len(parts) == len(p := x.split("/")) and all(map(fnmatch.fnmatchcase, parts, p)) for x in FILES)


def write(path, content, at=None):
    """In one move, and on the disk."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=KEPT, delete=False) as f:
        try:
            f.write(content)
            f.flush(), os.fsync(f.fileno())
            if at:
                os.utime(f.name, ns=(at, at))
            os.replace(f.name, path)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.remove(f.name)


class Moving:
    """`receive(command, file, most, timeout, given)` runs a command there and writes what it says into a file (lend.py)."""

    def __init__(self, receive):
        self.receive = receive
        try:
            with open(f"{KEPT}/list.json") as f:
                self.met, self.has = (lambda x: (x["machine"], x["files"]))(json.load(f))
        except (FileNotFoundError, ValueError, LookupError, TypeError):
            self.met, self.has = "", {}  # name -> size, time, since when it is gone there

    def says(self, command, most, timeout=60, given=b""):
        out = io.BytesIO()
        self.receive(command, out, most, timeout, given)
        return out.getvalue()

    def look(self):
        lines = self.says(LOOK, 8 << 20).decode(errors="surrogateescape").split("\n")
        first = re.fullmatch(r"([0-9a-f]{32}) (\d+)", lines[0])
        if not first or lines[-2:] != ["all", ""]:
            raise ValueError("it does not say which machine it is and what it has")
        there, database, all_ = {}, None, 0
        for size, at, name in (x.split(" ", 2) for x in lines[1:-2]):
            if name.startswith(f"{DATABASE} ") or name == DATABASE:
                database = [f"{size} {at} {name}", int(size)]
            elif fits(name) and 0 <= int(size) <= LARGEST and len(there) < MOST[0] and all_ + int(size) <= MOST[1]:
                there[name], all_ = [int(size), int(at.replace(".", ""))], all_ + int(size)
        return first[1], int(first[2]), there, database

    def arrive(self):
        """Is it a new machine? Then it gets what the one before it had, and hangs up."""
        os.makedirs(KEPT, mode=0o700, exist_ok=True)
        machine, chats, _, _ = self.look()
        if not self.met or machine == self.met or chats:
            return False
        self.give()
        self.remember(machine)
        return True

    def keep(self):
        """Brings what changed there."""
        machine, _, there, database = self.look()
        now = time.time()
        for name in self.has:
            if name != DATABASE:
                self.has[name][2:] = [] if name in there else (self.has[name][2:] or [now])
        changed = [n for n, x in there.items() if self.has.get(n, [])[:2] != x]
        while changed:  # (each lot is one file of theirs here, in memory)
            lot, changed = changed[:200], changed[200:]
            self.bring(lot, there)
        self.database(database, now)
        for name in [n for n, x in self.has.items() if n != DATABASE and x[2:] and now - x[2] > 30 * GONE]:
            with contextlib.suppress(FileNotFoundError):
                os.remove(f"{KEPT}/{name}")
            del self.has[name]
        self.remember(machine)

    def remember(self, machine):
        self.met = machine
        said = json.dumps({"machine": machine, "files": self.has}).encode()
        with contextlib.suppress(FileNotFoundError), open(f"{KEPT}/list.json", "rb") as f:
            if f.read() == said:
                return
        write(f"{KEPT}/list.json", said)

    def bring(self, names, there):
        # (one that is gone by now is left out, and one that grew meanwhile comes next time)
        out = self.says(f"cd && tar --ignore-failed-read --warning=no-failed-read --no-recursion -cf - -- {shlex.join(names)} 2> /dev/null; :", sum(there[n][0] for n in names) + (len(names) + 20) * 4096 + (1 << 20), 600)
        with tarfile.open(fileobj=io.BytesIO(out)) as tar:
            for m in tar:
                if m.isreg() and m.name in names and m.size <= LARGEST and (f := tar.extractfile(m)):
                    write(f"{KEPT}/{m.name}", f.read(), there[m.name][1])
                    self.has[m.name] = there[m.name]

    def database(self, seen, now):
        """At most once an hour, and an hour less often for each 10 MB that it has when packed."""
        if not seen:
            return
        has, size = self.has.get(DATABASE, ["", 0, 0]), os.path.getsize(f"{KEPT}/{DATABASE}.gz") if os.path.exists(f"{KEPT}/{DATABASE}.gz") else 0
        if seen[0] == has[0] or now - has[2] < max(3600, size / (10 << 20) * 3600):
            return
        with tempfile.NamedTemporaryFile(dir=KEPT, delete=False) as f:
            try:
                if self.receive(COPY, f, MOST[1], 1800) >= MOST[1]:
                    raise ValueError("what was said in the chats there is too much for here")
                f.seek(0)
                with gzip.open(f) as whole:  # (its end says whether all of it came)
                    if whole.read(16) != b"SQLite format 3\0":
                        raise ValueError("that is no database")
                    left = 2 * seen[1] + (256 << 20)  # (it grows while it is copied, but a small one can't unpack to no end)
                    while left > 0 and (part := whole.read(1 << 20)):
                        left -= len(part)
                    if left <= 0:
                        raise ValueError("that database is larger than it said")
                os.fsync(f.fileno())
                os.makedirs(os.path.dirname(f"{KEPT}/{DATABASE}"), mode=0o700, exist_ok=True)
                os.replace(f.name, f"{KEPT}/{DATABASE}.gz")
            finally:
                with contextlib.suppress(FileNotFoundError):
                    os.remove(f.name)
        self.has[DATABASE] = [seen[0], seen[1], now]

    def give(self):
        """All of it, to a machine that is new."""
        now = time.time()
        with tempfile.TemporaryFile(dir=KEPT) as f:
            with tarfile.open(fileobj=f, mode="w", format=tarfile.GNU_FORMAT) as tar:
                for name, x in self.has.items():
                    here = f"{KEPT}/{name}" + (".gz" if name == DATABASE else "")
                    if (name == DATABASE or fits(name) and (not x[2:] or now - x[2] < GONE)) and os.path.isfile(here):
                        m = tar.gettarinfo(here, os.path.relpath(here, KEPT))
                        m.mode, m.uid, m.gid, m.uname, m.gname = 0o600, 0, 0, "", ""
                        with open(here, "rb") as content:
                            tar.addfile(m, content)
                m = tarfile.TarInfo(".whole")  # (the last one)
                m.size, m.mode = 5, 0o600
                tar.addfile(m, io.BytesIO(b"whole"))
            f.seek(0)
            out = io.BytesIO()
            try:
                self.receive(GIVE, out, 100, 1800, f)
            except ConnectionError:  # (it ends there with this)
                if out.getvalue() != b"given\n":
                    raise
            if out.getvalue() != b"given\n":
                raise ValueError("it did not take it")
