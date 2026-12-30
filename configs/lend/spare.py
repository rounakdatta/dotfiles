#!/usr/bin/env python3
"""What exists only on the other computer, kept here as well, so that losing that machine loses no work.

There, `lend-spare` says what that is, and home (lend.py) fetches what changed, once an hour:
  - of every git repository in TOPS its remotes, branches, tags and checkouts as a list, and a bundle: the
    commits that no remote has, and each checkout as it is now, with its changed and its new files (not
    whether they were staged, and not what git ignores). The rest is on the remotes;
  - the files there that are in no repository;
  - the chats. These go where they would be had they been here: they can go on here, and what reads the
    chats of this computer (the archive, the count of tokens) has them too.
What is gone there goes here after 30 days, a chat never. A new machine there gets a new folder here;
that of the one before it stays, with a number, until somebody deletes it.

A new machine there also gets it all back by itself, where it was: `give_back` sends the copy of the one before it,
and `lend-spare again` there makes the folders of it.

  lend spare                      what is kept here
  lend spare restore DIR [FROM]   those folders again in DIR, which is new or empty, from this and the
                                  remotes. FROM: the folder of an earlier machine
"""
import concurrent.futures, contextlib, ctypes, fcntl, filecmp, functools, glob, hashlib, io, json, os, re, shlex, shutil, subprocess, sys, tarfile, tempfile, threading, time, urllib.parse

HOME = os.path.expanduser("~")
TOPS = ("work", ".cache/claude-ptc")  # the notes on work name files in the second
CHATS = {".claude/projects": re.compile(r"-home-rounak-work[^/]*/.+\.jsonl"), ".codex/sessions": re.compile(r".+\.jsonl")}
MADE = ".local/share/lend/spare"  # there: the repositories' lists and bundles
KEPT = f"{HOME}/.local/share/lend/from-there"
LAST = ".local/share/lend/from-last"  # there: the copy of the machine before it
SKIP = {"node_modules", ".venv", "venv", "__pycache__", "target", ".terraform", ".next", ".gradle", ".direnv", ".git"}
BIG = 50 << 20  # larger files are not work
MOST = 10 << 30  # what all of it may take here (without the chats)
MANY = 300_000  # files
ALL = "*"  # in the list of what came: when all of it was last there
FREE = 20 << 30  # what stays free on this disk, whatever the other side has (of a small one, a tenth)
ENV = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null", "GIT_LITERAL_PATHSPECS": "1",
       **{f"GIT_{who}_{what}": v for who in ("AUTHOR", "COMMITTER")  # (the same again is the same commit)
          for what, v in (("NAME", "spare"), ("EMAIL", "spare@example.com"), ("DATE", "2000-01-01T00:00:00Z"))}}
MIDDLE = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "REBASE_HEAD")  # what a checkout is in the middle of


def room(size=0):
    """May so much more come? (A full disk stops everything at home.)"""
    disk = shutil.disk_usage(HOME)
    return disk.free - size > min(FREE, disk.total // 10)


def force(f):
    """What was written into it is on the disk, and not only on its way there. (Else a hard reset can leave its name with nothing in it.)"""
    f.flush(), os.fsync(f.fileno())


def force_all(folder):
    """The same for everything that was written on that disk, at once: for a thousand small files one by one takes minutes."""
    at = os.open(folder, os.O_RDONLY)
    try:
        if ctypes.CDLL(None, use_errno=True).syncfs(at):
            raise OSError(ctypes.get_errno(), "syncfs")
    finally:
        os.close(at)


def write(path, content):
    """In one move: whatever happens, there is what was there before, or this."""
    with open(f"{path}.new", "w") as f:
        f.write(content)
        force(f)
    os.replace(f"{path}.new", path)


def run(folder, *args, given=b"", env=ENV):
    done = subprocess.run(["git", "-C", folder, *args], capture_output=True, input=given, env=env)
    if done.returncode < 0:  # (when there is too little memory, say. Then what it did not print is no answer)
        raise ValueError(f"a git in {folder} was killed")
    return done


def git(folder, *args, index=None, given=None, env=ENV):
    done = run(folder, *args, given=given or b"", env=env | ({"GIT_INDEX_FILE": index} if index else {}))
    if done.returncode:
        raise ValueError(f"git {next(x for x in args if x[0] != '-' and '=' not in x)} in {folder}: {done.stderr.decode(errors='replace').strip()[-300:]}")
    return done.stdout.decode(errors="surrogateescape").strip("\n")


def commit(folder, name="HEAD"):
    return run(folder, "rev-parse", "-q", "--verify", "--end-of-options", f"{name}^{{commit}}").stdout.decode().strip()  # nothing: there is none


# -- there -----------------------------------------------------------------------------------------

def small(path):
    try:
        return os.lstat(path).st_size <= BIG
    except OSError:
        return True  # (deleted, which is a change too)


def look(top, trouble):
    """The checkouts in a folder, and the files that are in none."""
    checkouts, loose, todo = [], [], [(top, False)]
    while todo:
        folder, inside = todo.pop()
        try:
            found = sorted(os.scandir(folder), key=lambda e: e.name)
        except FileNotFoundError:
            continue
        except OSError as e:
            inside or trouble(f"{folder}:", e.strerror)  # (in a repository it is git that says so)
            continue
        names = {e.name for e in found}
        if bare := {"HEAD", "objects", "refs"} <= names:
            checkouts.append(folder)
        elif ".git" in names:
            checkouts.append(folder)
            inside = True
        for e in [] if bare else found:
            if e.is_dir(follow_symlinks=False):
                todo += [(e.path, inside)] if e.name not in SKIP else []
            elif not inside and e.is_file(follow_symlinks=False) and small(e.path):
                loose.append(e.path)
    return checkouts, loose


def settings(repository, which):
    """What its configuration has of these: {name: {word: value}}."""
    done, out = run(repository, "config", "-z", "--get-regexp", which), {}
    for line in done.stdout.decode(errors="surrogateescape").split("\0"):
        key, _, value = line.partition("\n")
        if value:
            name, word = key.split(".", 1)[1].rsplit(".", 1)
            out.setdefault(name, {}).setdefault(word, value)
    return out


def now(copy, checkout, head, trouble):
    """A commit with the checkout as it is now, made in `copy`: the repository itself notices nothing."""
    own, index = f"{git(checkout, 'rev-parse', '--absolute-git-dir')}/index", f"{copy}/index"
    here = lambda *a, given=(): git(checkout, "--git-dir", copy, "--work-tree", checkout, *a, index=index, given="".join(f"{x}\0" for x in given).encode(errors="surrogateescape"))
    with contextlib.suppress(FileNotFoundError):
        os.remove(index)
    if os.path.exists(own):
        shutil.copyfile(own, index)
    changed = {x for x in here("ls-files", "-z", "--modified", "--deleted", "--others", "--exclude-standard").split("\0")
               if x and x[-1] != "/" and small(f"{checkout}/{x}")}  # (with a slash: another checkout inside)
    changed |= {x.partition("\t")[2] for x in here("ls-files", "-z", "--unmerged").split("\0") if x}
    # (Where a folder is a link by now, git takes what was in it neither as there nor as gone.)
    top, real = os.path.realpath(checkout), functools.cache(os.path.realpath)
    if gone := {x for x in changed if "/" in x and real(f"{checkout}/{os.path.dirname(x)}") != f"{top}/{os.path.dirname(x)}"}:
        here("update-index", "--force-remove", "-z", "--stdin", given=gone)
    tries = 100

    def add(paths):
        """One that can't be read is said and left out, and only that one. One that is gone since is gone."""
        nonlocal tries
        try:
            return here("update-index", "--add", "--remove", "--replace", "-z", "--stdin", given=paths)
        except ValueError as e:
            tries -= 1
            if not tries:
                raise ValueError(f"too many files of {checkout} can't be read, or come and go: {e}") from None
            if len(paths) > 1:
                add(paths[:len(paths) // 2]), add(paths[len(paths) // 2:])
            elif os.path.lexists(f"{checkout}/{paths[0]}"):
                trouble(e)
            else:
                add(paths)

    if changed - gone:
        add(sorted(changed - gone))
    tree = here("write-tree")
    if head and tree == git(checkout, "rev-parse", "HEAD^{tree}"):
        return head
    # (In the middle of a merge, some of its files are only in the other parent's history.)
    parents = dict.fromkeys(x for x in (head, *(commit(checkout, x) for x in MIDDLE)) if x)
    return here("commit-tree", tree, *(y for x in parents for y in ("-p", x)), "-m", f"{checkout} as it was")


def short(path):
    """A file name for a path, and for that one only."""
    name = urllib.parse.quote(path, safe="", errors="surrogateescape")
    return name if len(name) < 200 else f"{name[:150]}-{hashlib.sha256(name.encode()).hexdigest()[:16]}"


def elsewhere(url):
    """Is this address on another machine? (Git's own rule: a colon before the first slash.)"""
    return ":" in url.split("/")[0] and not url.startswith("file:")


def ref_of(path):
    return f"refs/now/{hashlib.sha256(path.encode(errors='surrogateescape')).hexdigest()[:16]}"


def bundle(repository, checkouts, made, trouble):
    """Makes the bundle of one repository, and then the list of what else it takes to have its checkouts again."""
    path_of = lambda x: os.path.relpath(x, HOME) if x.startswith(f"{HOME}/") else x
    out = f"{made}/{short(path_of(checkouts[0]))}"
    remotes = {n: re.sub(r"^(https?://)[^/]*@", r"\1", x["url"]) for n, x in settings(repository, r"^remote\..*\.url$").items() if "url" in x}  # (without a password in it)
    about = {"remotes": remotes, "follows": settings(repository, r"^branch\..*\.(remote|merge)$"), "checkouts": [], "bundle": False}
    try:
        with open(f"{out}.json") as f:
            before = json.load(f)
    except (FileNotFoundError, ValueError):
        before = {}
    with tempfile.TemporaryDirectory(dir=made) as copy:
        git(copy, "init", "-q", "--bare")
        with open(f"{copy}/objects/info/alternates", "w") as f:
            f.write(f"{repository}/objects\n")
        for f in ("shallow", "info/exclude"):
            if os.path.exists(f"{repository}/{f}"):
                shutil.copyfile(f"{repository}/{f}", f"{copy}/{f}")
        listed = lambda what, *where: [x.split(" ") for x in git(repository, "for-each-ref", f"--format={what}", *where).splitlines()]
        far = [n for n, url in remotes.items() if elsewhere(url)]  # (one on this machine is gone with it, so what only that has comes along)
        remote = {ref: x for ref, x in listed("%(refname) %(objectname)", "refs/remotes") if ref.startswith(tuple(f"refs/remotes/{n}/" for n in far))}
        about["branches"] = dict(listed("%(refname) %(objectname)", "refs/heads"))
        # (A remote can have thousands of tags, and gives them again. Only one on a commit that was checked out here can be from here.)
        was_here = {x.split(" ", 2)[1] for log in (f"{repository}/logs/HEAD", *glob.glob(f"{glob.escape(repository)}/worktrees/*/logs/HEAD")) if os.path.exists(log)
                    for x in open(log, errors="replace") if x.count(" ") > 1}
        about["tags"] = {ref: x for ref, x, of in listed("%(refname) %(objectname) %(*objectname)", "refs/tags") if (of or x) in was_here}
        mine, tips = {**about["branches"], **about["tags"]}, set()
        if commit(repository, "refs/stash"):
            mine |= {f"refs/stashes/{i}": x for i, x in enumerate(git(repository, "log", "-g", "--format=%H", "refs/stash").splitlines())}
        for checkout in checkouts:
            head, bare = commit(checkout), git(checkout, "rev-parse", "--is-bare-repository") == "true"
            branch = run(checkout, "symbolic-ref", "-q", "--short", "HEAD").stdout.decode(errors="surrogateescape").strip()
            try:
                is_now = head if bare else now(copy, checkout, head, trouble)
            except ValueError as e:  # (what was kept of it stays, and the others go on)
                trouble(e)
                is_now = next((c["now"] for c in before.get("checkouts", ()) if c["path"] == path_of(checkout)), "") or head
                if is_now and not commit(copy, is_now):
                    git(copy, "fetch", "-q", f"{out}.bundle", ref_of(path_of(checkout)))
            about["checkouts"].append({"path": path_of(checkout), "branch": branch, "head": head, "now": is_now, "bare": bare})
            mine |= {ref_of(path_of(checkout)): is_now} if is_now else {}
            tips |= {head, *(commit(checkout, x) for x in MIDDLE)} - {""}
        about["key"] = hashlib.sha256("".join(f"{x} {ref}\n" for ref, x in sorted({**remote, **mine}.items())).encode()).hexdigest()
        if before.get("key") == about["key"] and (not before["bundle"] or os.path.exists(f"{out}.bundle")):
            about["bundle"] = before["bundle"]
        else:
            tips |= {x for ref, x in mine.items() if not ref.startswith("refs/now/")}
            about["bundle"], cannot = pack(repository, copy, far, remote, mine, tips)
            for ref in cannot:
                checkout = next((c for c in about["checkouts"] if ref_of(c["path"]) == ref), None)
                if about["tags"].pop(ref, None) or checkout and checkout["now"] == checkout["head"]:
                    continue
                trouble(f"{repository}:", f"the changed files of {checkout['path']}" if checkout else ref, "can't be packed")
                about["key"] = ""  # (so that it is tried again next time)
                if checkout:
                    checkout["now"] = checkout["head"]
            if not about["bundle"]:
                with contextlib.suppress(FileNotFoundError):
                    os.remove(f"{out}.bundle")
            elif not os.path.exists(f"{out}.bundle") or not filecmp.cmp(f"{copy}/new", f"{out}.bundle", shallow=False):
                with open(f"{copy}/new", "rb") as f:
                    force(f)
                os.replace(f"{copy}/new", f"{out}.bundle")
    if about != before:
        write(f"{out}.json", json.dumps(about, indent=1))


def pack(repository, copy, far, remote, mine, tips):
    """Makes the bundle: what `mine` has and no remote in `far`. (Is there anything? Which of them can't be packed?)

    Most clones here leave out the files of old commits until they are needed. If the branch that such a commit
    was on is gone from the remote, git would have to pack what isn't here. Then the bundle builds on the commits
    that once came from the remote, instead of having them in it: it still gives those by their number."""
    beyond, cannot = [], []
    walk = lambda folder, *a, given=b"": run(folder, "rev-list", *a, "--not", *(f"--remotes={n}" for n in far), given=given)
    for how in ("as it is", "on what came from the remote", "without what can't be packed"):
        if how == "on what came from the remote":
            given = "\n".join(sorted(tips)).encode()
            every, from_here = (set(walk(repository, "--stdin", *x, given=given).stdout.decode().split()) for x in ((), ("--exclude-promisor-objects",)))
            beyond = sorted(every - from_here) if from_here or settings(repository, r"^remote\..*\.promisor$") else []
            if not beyond:
                continue
        elif how == "without what can't be packed":
            cannot = [ref for ref in mine if walk(copy, "--objects", "--quiet", "--stdin", given="".join(f"{x}\n" for x in (ref, *(f"^{x}" for x in beyond))).encode()).returncode]
            mine = {ref: x for ref, x in mine.items() if ref not in cannot}
        with open(f"{copy}/packed-refs", "w") as f:
            f.write("# pack-refs with: sorted \n" + "".join(f"{x} {ref}\n" for ref, x in sorted({**remote, **mine}.items())))
        try:
            git(copy, "-c", "pack.threads=1", "bundle", "create", f"{copy}/new", "--branches", "--tags", "--glob=refs/stashes/*", "--glob=refs/now/*", "--stdin", "--not", "--remotes",
                given="".join(f"^{x}\n" for x in beyond).encode())
            return True, cannot
        except ValueError as e:
            if "empty bundle" in str(e):  # the remotes have it all
                return False, cannot
            if how == "without what can't be packed":
                raise


def machine():
    """What tells this machine, and this disk of it, from the one that home may have had to do with before."""
    path = f"{HOME}/{os.path.dirname(MADE)}/machine"
    if not os.path.exists(path):
        write(path, os.urandom(16).hex())
    with open(path) as f:
        return f.read()


def there():
    """Prints which machine this is, every file that home should have, with its size and time and whether it can be run, and what could not be kept."""
    made = f"{HOME}/{MADE}"
    os.makedirs(made, exist_ok=True)
    only = open(f"{made}.lock", "w")
    fcntl.flock(only, fcntl.LOCK_EX)  # one at a time: that of a connection which is gone may still be at it
    print(json.dumps({"machine": machine()}), flush=True)  # (and if ours is gone by now, this ends here)
    for left in glob.glob(f"{made}/tmp*"):  # by one that was killed
        shutil.rmtree(left, ignore_errors=True)
    files, repositories, unknown = [], {}, []
    trouble = lambda *what: print(json.dumps({"trouble": " ".join(map(str, what))[:400]}))
    for top in TOPS:
        checkouts, loose = look(f"{HOME}/{top}", trouble)
        files += loose
        for checkout in checkouts:
            try:
                repository = os.path.realpath(git(checkout, "rev-parse", "--path-format=absolute", "--git-common-dir"))
                if repository not in repositories:  # (the main one comes first, and some may be elsewhere)
                    known = (x[9:] for x in git(checkout, "worktree", "list", "--porcelain").splitlines() if x.startswith("worktree "))
                    repositories[repository] = [x for x in known if os.path.exists(f"{x}/.git")]
                if os.path.realpath(checkout) not in map(os.path.realpath, repositories[repository]):  # (moved or copied by hand, or a submodule)
                    repositories[repository].append(checkout)
            except ValueError as e:
                trouble(e)
                unknown.append(checkout)
    for repository, checkouts in repositories.items():
        try:
            bundle(repository, checkouts, made, trouble)
        except Exception as e:  # (one repository can only fail itself; what was kept of it stays)
            trouble(repository, type(e).__name__, e)
    current = {short(os.path.relpath(x[0], HOME) if x[0].startswith(f"{HOME}/") else x[0]) for x in repositories.values()}
    for f in sorted(os.listdir(made)):  # (each bundle before its list)
        name, kind = os.path.splitext(f)
        if kind in (".bundle", ".json"):
            if name in current or unknown:
                files.append(f"{made}/{f}")
            else:  # that repository is gone
                os.remove(f"{made}/{f}")
    for root, fits in CHATS.items():
        files += [p for d, _, fs in os.walk(f"{HOME}/{root}") for f in fs if fits.fullmatch(os.path.relpath(p := f"{d}/{f}", f"{HOME}/{root}")) and not os.path.islink(p)]
    for path in files:
        try:
            s = os.stat(path)
            print(json.dumps([os.path.relpath(path, HOME), s.st_size, s.st_mtime_ns, s.st_mode >> 6 & 1]))
        except FileNotFoundError:  # (gone meanwhile)
            pass
    print(json.dumps("all"))


# -- at home ---------------------------------------------------------------------------------------

def announced(line):
    """One file of the list from there: its name, size and time, and whether it can be run."""
    if not isinstance(line, list) or [type(x) for x in line] != [str, int, int, int] or not all(0 <= x < 1 << 63 for x in line[1:]) or line[0] == ALL:
        raise ValueError(f"not a file: {line!r:.100}")
    return line


def is_chat(name):
    return name.startswith(tuple(f"{x}/" for x in CHATS))


def has_it(name, size):
    """Is what came once still here, all of it? (A chat may have been deleted here, on purpose, or it went on.)"""
    here = [os.path.getsize(x) for x in (f"{KEPT}/{name}", f"{HOME}/{name}")[:1 + is_chat(name)] if os.path.isfile(x)]
    return (not here or max(here) >= size) if is_chat(name) else here == [size]


class Spare:
    """Home's half. `receive(command, file, most)` runs a command there and writes what it says into a file (lend.py)."""

    def __init__(self, receive):
        self.receive, self.has = receive, {}  # name -> size, time, when it was last there, whether it can be run
        self.came, self.trouble = 0, []  # bytes, and what could not be kept, last time
        self.lots, self.lot = {}, (None, {})  # name -> those it comes with, and the lot that is here: {name: (when it changed, its size, where it is)}

    def fetch(self):
        """Brings what changed. Returns how many files came."""
        self.came, self.trouble, files, start, last, failed = 0, [], 0, time.time(), None, set()
        os.makedirs(KEPT, exist_ok=True)
        for left in glob.glob(f"{KEPT}/tmp*"):  # by one that was killed
            os.remove(left)
        with tempfile.TemporaryFile(dir=os.path.dirname(KEPT)) as said:
            self.receive("nice -n 19 lend-spare", said, 64 << 20, 1800)
            said.seek(0)
            self.from_machine(json.loads(said.readline() or "0"))
            self.has = listed()
            takes = sum(x[0] for n, x in self.has.items() if not is_chat(n))
            self.plan(said)
            try:
                for line in said:
                    last = line = json.loads(line)
                    if isinstance(line, dict):
                        self.wrong(line.get("trouble"))
                    if isinstance(line, dict) or line == "all":
                        continue
                    name = None
                    try:
                        name, size, changed, runs = announced(line)
                        if had := self.has.get(name):
                            had[2] = start  # (it is still there, whether or not it can be brought)
                        if not had or had[:2] + had[3:] != [size, changed, runs] or not has_it(name, size):
                            if name.startswith(f"{MADE}/") and f"{os.path.splitext(name)[0]}.bundle" in failed:
                                continue  # (a list is of no use with another bundle than its own)
                            if not room(size):
                                raise ConnectionError("this disk is nearly full, so nothing more is kept from there")
                            more = 0 if is_chat(name) else size - (had or [0])[0]
                            if takes + more > MOST or not had and len(self.has) >= MANY:
                                raise ValueError(f"no room for {name}: the copy may take {MOST >> 30} GB and {MANY} files")
                            self.bring(name, size, changed, runs)
                            files, takes = files + 1, takes + more
                        self.has[name] = [size, changed, start, runs]
                    except ConnectionError:
                        raise
                    except (ValueError, OSError) as e:
                        failed.add(name)
                        if "No such file" not in str(e):  # (gone since it was listed: what was here stays)
                            self.wrong(e)
                if last == "all":  # (cut off, it could seem that all the rest is gone there)
                    self.has[ALL] = [0, 0, start, 0]
                    for name in [n for n, x in self.has.items() if start - x[2] > 30 * 86400]:
                        if name != ALL and os.path.isfile(f"{KEPT}/{name}") and not is_chat(name):
                            os.remove(f"{KEPT}/{name}")
                        del self.has[name]
                else:
                    self.wrong("its list was cut off")
            finally:
                self.leave()
                write(f"{KEPT}/list.json", json.dumps(self.has))
        return files

    def plan(self, said):
        """Thousands of small files come in lots: a question for each of them would take longer than they do."""
        start, lot, bytes_, words = said.tell(), [], 0, 0
        self.lots, self.lot = {}, (None, {})
        for line in said:
            try:
                name, size, changed, _ = announced(json.loads(line))
            except ValueError:  # (that is said later)
                continue
            if is_chat(name) or size > 1 << 20 or self.has.get(name, [])[:2] == [size, changed]:
                continue
            if len(lot) >= 1000 or bytes_ + size > 16 << 20 or words + len(name) > 60_000:
                lot, bytes_, words = [], 0, 0
            lot.append(name)
            self.lots[name], bytes_, words = lot, bytes_ + size, words + len(shlex.quote(name)) + 1
        said.seek(start)

    def from_lot(self, name, size, changed):
        """Where it is, with the others of its lot, or None: then it has to come alone."""
        lot = self.lots.get(name, ())
        if len(lot) < 2:
            return None
        if self.lot[0] is not lot:
            self.leave()
            self.lot, out = (lot, {}), io.BytesIO()
            with contextlib.suppress(ValueError, tarfile.TarError, OverflowError):
                self.receive(f"tar --no-recursion --ignore-failed-read --warning=no-failed-read -cf - -- {shlex.join(lot)} 2> /dev/null; :", out, (16 << 20) + len(lot) * 4096 + (1 << 20), 900)
                out.seek(0)
                with tarfile.open(fileobj=out) as tar:
                    for m in tar:
                        if m.isreg() and m.size <= 1 << 20 and m.name not in self.lot[1] and (content := tar.extractfile(m)):
                            with tempfile.NamedTemporaryFile(dir=KEPT, delete=False) as f:
                                self.lot[1][m.name] = int(m.mtime), m.size, f.name
                                f.write(content.read())
            force_all(KEPT)
        at, its, path = self.lot[1].get(name, (0, 0, None))
        if (at, its) != (changed // 10**9, size):
            return None
        del self.lot[1][name]
        self.came += size
        return path

    def leave(self):
        """What came with a lot and was not wanted after all."""
        for _, _, path in self.lot[1].values():
            os.remove(path)
        self.lot = None, {}

    def by_itself(self, name, size):
        with tempfile.NamedTemporaryFile(dir=KEPT, delete=False) as f:
            try:
                self.came += self.receive(f"head -c {size} -- {shlex.quote(name)}", f, size)
                force(f)
            except BaseException:
                os.remove(f.name)
                raise
        return f.name

    def wrong(self, what):
        self.trouble += [re.sub(r"[^ -~]", "?", str(what))[:300]] if len(self.trouble) < 20 else []

    def from_machine(self, said):
        """A new machine there, or one that begins with an empty disk, does not write over what the last one had."""
        new = str(said.get("machine")) if isinstance(said, dict) else ""
        if not re.fullmatch(r"[0-9a-f]{32}", new):
            raise ValueError("it does not say which machine it is, so nothing is kept from there")
        try:
            with open(f"{KEPT}/machine") as f:
                old = f.read()
        except FileNotFoundError:
            old = ""
        if old and old != new:
            free = [x for x in (f"{KEPT}.1", f"{KEPT}.2") if not os.path.exists(x)]
            if not free and (went := sorted((x for x in earlier() if os.path.exists(f"{x}/given")), key=os.path.getmtime)):
                shutil.rmtree(went[0])  # (the machine after it got all of it)
                free = went[:1]
            if not free:
                raise ValueError(f"another new machine there, and the copies of two earlier ones are here. Delete {KEPT}.1 or .2 if nobody needs it, else nothing more is kept")
            os.rename(KEPT, free[0])
            os.makedirs(KEPT)
            write(f"{KEPT}/owed", free[0])
        if old != new:
            write(f"{KEPT}/machine", new)

    def says(self, command, timeout=60, given=b""):
        out = io.BytesIO()
        self.receive(command, out, 1 << 20, timeout, given)
        return out.getvalue().decode(errors="replace")

    def give_back(self):
        """To a new machine: the chats and the work of the one before it. Call it now and then: it says how far that is, or None if nothing is owed."""
        try:
            with open(f"{KEPT}/owed") as f:
                old = f.read()
        except FileNotFoundError:
            return None
        said = self.says(f"cat {LAST}/said 2> /dev/null; :").strip().split("\n")
        if said == [""] and os.path.isdir(old):
            def send(folder, names, command):
                with tempfile.TemporaryFile(dir=os.path.dirname(KEPT)) as listing:
                    listing.write("".join(f"{x}\0" for x in names).encode(errors="surrogateescape"))
                    listing.seek(0)
                    p = subprocess.Popen(["nice", "-n", "19", "tar", "-C", folder, "--null", "--no-recursion", "--ignore-failed-read", "--warning=no-failed-read", "-cf", "-", "-T", "-"], stdin=listing, stdout=subprocess.PIPE)
                try:
                    self.says(command, 6 * 3600, p.stdout)
                finally:
                    p.stdout.close()
                    if p.wait():
                        raise ValueError(f"tar ended with {p.returncode}")
            chats = [n for n in listed(old) if is_chat(n)]
            for folder in (HOME, old):  # (where a chat went on in both places, both have it: here it may be longer)
                send(folder, [n for n in chats if os.path.isfile(f"{folder}/{n}")], "cd && umask 077 && tar --skip-old-files -xf -")
            files = [os.path.relpath(f"{d}/{f}", old) for d, _, fs in os.walk(old) for f in fs]
            send(old, [n for n in files if not is_chat(n)], f"cd && umask 077 && rm -rf {LAST}.new && mkdir -p {LAST}.new && tar -C {LAST}.new -xf - && echo waiting > {LAST}.new/said && mv -T {LAST}.new {LAST}")
            said = ["waiting"]
        if said[-1] == "all of it" or "not whole" in said[-1] or not os.path.isdir(old):
            if os.path.isdir(old):
                write(f"{old}/given", "\n".join(said))
            os.remove(f"{KEPT}/owed")
            return "its work is there again: " + ("all of it" if said[-1] == "all of it" else "\n  ".join(x for x in said if "whole" in x))
        self.says("cd && { nohup nice -n 5 lend-spare again > /dev/null 2>&1 < /dev/null & } && :")  # (one at a time: another one ends at once)
        return f"the work of the machine before it is coming back: {said[-1]}"

    def aside(self, path):
        """Something else has this name now. What is here under it gets another one, and goes when its 30 days are over."""
        at = int(time.time())
        while os.path.lexists(f"{path}.was-{at}"):  # (back and forth within a second)
            at += 1
        new = f"{path}.was-{at}"
        os.rename(path, new)
        old, new = (os.path.relpath(x, KEPT) for x in (path, new))
        for n in [n for n in self.has if n == old or n.startswith(f"{old}/")]:
            self.has[new + n[len(old):]] = self.has.pop(n)

    def place(self, name):
        """Where a file from there goes. The name is theirs, so nothing gets out of the folders meant for it, and nothing here becomes a repository, whose settings can run a program."""
        parts = name.split("/")
        if os.path.normpath(name) != name or any(ord(c) < 32 for c in name) or ".git" in parts or parts[-1] == "HEAD":
            raise ValueError(f"not a name for here: {name!r:.100}")
        for root, fits in CHATS.items():
            if name.startswith(f"{root}/") and fits.fullmatch(name[len(root) + 1:]):
                top, path = f"{HOME}/{root}", f"{HOME}/{name}"
                break
        else:
            if not name.startswith(tuple(f"{x}/" for x in (*TOPS, MADE))):
                raise ValueError(f"not a name for here: {name!r:.100}")
            top, path = KEPT, f"{KEPT}/{name}"
            if os.path.isdir(path) and not os.path.islink(path):  # a file is there now where a folder was,
                self.aside(path)
            up = path
            while (up := os.path.dirname(up)) != KEPT:  # or a folder where a file was
                if os.path.isfile(up):
                    self.aside(up)
        if not f"{os.path.realpath(os.path.dirname(path))}/".startswith(f"{os.path.realpath(top)}/") or os.path.islink(path):
            raise ValueError(f"a link is in the way of {name}")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        return path

    def bring(self, name, size, changed, runs):
        path = self.place(name)
        if is_chat(name) and os.path.exists(path):
            s = os.stat(path)
            if (s.st_size, s.st_mtime_ns) == (size, changed) or self.goes_on(name, path, s.st_size, size, changed):
                return
            path = f"{KEPT}/{name}"  # it went on in both places: both stay
            os.makedirs(os.path.dirname(path), exist_ok=True)
        here = self.from_lot(name, size, changed) or self.by_itself(name, size)
        try:
            os.chmod(here, 0o700 if runs and not is_chat(name) else 0o600)
            os.utime(here, ns=(changed, changed))
            os.replace(here, path)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.remove(here)

    def goes_on(self, name, path, have, size, changed):
        """A chat only ever grows, so its new end is enough. False: these two are not the same chat any more."""
        both = min(have, size)
        start = max(0, both - 4096)
        with tempfile.TemporaryFile(dir=KEPT) as new:
            self.came += self.receive(f"tail -c +{start + 1} -- {shlex.quote(name)} | head -c {size - start}", new, size - start)
            new.seek(0)
            with open(path, "rb") as f:
                f.seek(start)
                if f.read(both - start) != new.read(both - start):
                    return False
            if size > have:
                with open(path, "ab") as f:
                    if f.tell() != have:  # it goes on here as well, just now
                        return False
                    shutil.copyfileobj(new, f)
                    force(f)
                os.utime(path, ns=(changed, changed))
        return True


# -- the day that machine is gone --------------------------------------------------------------------

MINE = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}  # (with my own configuration: the remotes ask who I am)
# What is in a bundle comes from there, so git looks closely. (These three are only old, and common.)
STRICT = ["-c", "fetch.fsckObjects=true", *(y for x in ("badTimezone", "zeroPaddedFilemode", "missingSpaceBeforeDate") for y in ("-c", f"fetch.fsck.{x}=ignore"))]
ID, NAME, URL = re.compile(r"[0-9a-f]{40,64}"), re.compile(r"(?!-)[^\0-\x20\x7f~^:?*\[\\]+"), re.compile(r"(https?|ssh|git|git\+ssh)://[^-\s]\S*|([\w.-]+@)?\w[\w.-]*:(?!:)\S+")
FOLDER = re.compile(r"(?!-)[^\0-\x1f\x7f]+")  # (of a remote that was on that machine: nothing is fetched from it)


def needs(kept):
    """The commits that a bundle builds on."""
    out = []
    with open(kept, "rb") as f:
        while (line := f.readline(4096)) not in (b"", b"\n"):
            if found := re.match(rb"-([0-9a-f]{40,64})\b", line):
                out.append(found[1].decode())
    return out


def again(about, kept, to, others):
    """One repository with its checkouts. Returns what is missing. `others`: those that are here again by now. The list is from the other computer, so nothing in it is trusted to stay in this folder."""
    missing, git_ = [], lambda *a: git(*a, env=MINE)

    def inside(path):
        full = os.path.normpath(f"{to}/{'outside' if path.startswith('/') else ''}/{path}")
        if ".git" in path.split("/") or not os.path.realpath(full).startswith(f"{os.path.realpath(to)}/"):
            raise ValueError(f"{path!r} leads out of {to}")
        return full

    def fits(what, x):
        if not isinstance(x, str) or not what.fullmatch(x):
            raise ValueError(f"not what it should be: {x!r:.100}")
        return x

    def tries(*a):
        try:
            return git_(*a) or True
        except ValueError as e:
            missing.append(str(e))

    first = inside(about["checkouts"][0]["path"])
    os.makedirs(first, exist_ok=True)
    git_(first, "init", "-q", *(["--bare"] if about["checkouts"][0]["bare"] else []))
    remotes, far = [], []
    for name, url in about["remotes"].items():
        try:
            git_(first, "remote", "add", fits(NAME, name), fits(URL if elsewhere(url) else FOLDER, url))
        except (ValueError, AttributeError) as e:  # (the rest does not need it)
            missing.append(f"its remote {name!r:.60}: {e}")
            continue
        remotes.append(name)
        if elsewhere(url):
            far.append(name)
            tries(first, "fetch", "-q", "--tags", "--force", name)  # (one may be gone by now, and two may have the same tag)

    def bring(*commits):
        """Those of a branch that is gone from its remote: GitHub still gives them by their number. Or of a folder of which this was a clone."""
        for x in commits:
            for name in (*far, *(o for o in others if commit(o, x))) if x and not commit(first, fits(ID, x)) else ():
                with contextlib.suppress(ValueError):
                    git_(first, "fetch", "-q", "--no-tags", name, x)
                    break

    if about["bundle"]:
        bring(*needs(kept))
        tries(first, *STRICT, "fetch", "-q", "--update-head-ok", kept, *(f"+refs/{x}/*:refs/{x}/*" for x in ("heads", "tags", "stashes", "now")))
    bring(*about["branches"].values(), *(c["head"] for c in about["checkouts"]))
    for ref, at in {**about["branches"], **about["tags"]}.items():
        if not ref.startswith(("refs/heads/", "refs/tags/")):
            raise ValueError(f"not a branch: {ref!r:.100}")
        if run(first, "cat-file", "-e", fits(ID, at)).returncode:
            missing.append(f"{ref}: neither the copy nor a remote has {at[:12]}")
        else:
            tries(first, "update-ref", ref, at)
    for branch, x in about["follows"].items():
        if f"refs/heads/{branch}" in about["branches"] and x.get("remote") in (*remotes, ".") and str(x.get("merge")).startswith("refs/heads/"):
            [tries(first, "config", f"branch.{branch}.{word}", x[word]) for word in ("remote", "merge")]
    stashes = git_(first, "for-each-ref", "--format=%(refname)", "refs/stashes").split()
    for ref in sorted(stashes, key=lambda x: -int(x.rsplit("/", 1)[1])):
        tries(first, "stash", "store", "-m", git_(first, "log", "-1", "--format=%s", ref).strip(), commit(first, ref))
    for c in about["checkouts"]:
        path, head, branch = inside(c["path"]), c["head"] and commit(first, fits(ID, c["head"])), c["branch"] and fits(NAME, c["branch"])
        is_now = c["now"] and (commit(first, fits(ID, c["now"])) or commit(first, ref_of(c["path"])))
        if c["now"] and not is_now or c["head"] and not head:
            missing.append(f"{c['path']}: not as it was" + ("" if is_now or head else ", and nothing of it"))
        if c["bare"]:
            tries(first, "symbolic-ref", "HEAD", f"refs/heads/{branch}") if branch else None
        if c["bare"] or not (is_now or head):
            continue
        if path != first:
            if os.path.isdir(path) and os.listdir(path):  # (loose files from before there was a repository)
                os.rename(path, f"{path}.loose")
            git_(first, "worktree", "add", "-q", "--detach", "--no-checkout", path, is_now or head)
        git_(path, "read-tree", "-u", "--reset", is_now or head)
        if branch:
            git_(path, "symbolic-ref", "HEAD", f"refs/heads/{branch}")
        elif head:
            git_(path, "update-ref", "--no-deref", "HEAD", head)
        git_(path, "reset", "-q") if commit(path) else git_(path, "read-tree", "--empty")
    if not missing:
        for ref in git_(first, "for-each-ref", "--format=%(refname)", "refs/stashes", "refs/now").split():
            git_(first, "update-ref", "-d", ref)
    others.append(first)
    return missing


def go_on(source):
    """There, on a machine that is new: the work of the one before it, where it was, out of its copy. What is here already stays.
    It may be ended at any time, and goes on from there."""
    only = open(f"{source}.lock", "w")
    try:
        fcntl.flock(only, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return
    has, said, state = listed(source), [], {}
    with contextlib.suppress(FileNotFoundError, ValueError), open(f"{source}/state.json") as f:
        state = json.load(f)
    lock, others = threading.Lock(), []

    def say(words):
        with lock:
            said.append(re.sub(r"[^ -~]", "?", str(words)))
            write(f"{source}/said", "\n".join(said) + "\n")

    def mark(name, how):
        with lock:
            state[name] = how
            write(f"{source}/state.json", json.dumps(state))

    was_there = lambda name: name not in has or has[name][2] >= has.get(ALL, [0, 0, 0])[2]  # (and not deleted before the end)
    say("the loose files")
    for top in TOPS:
        for folder, _, files in os.walk(f"{source}/{top}"):
            for path in (f"{folder}/{f}" for f in files):
                name = os.path.relpath(path, source)
                if was_there(name) and not os.path.lexists(f"{HOME}/{name}"):
                    os.makedirs(os.path.dirname(f"{HOME}/{name}"), exist_ok=True)
                    shutil.copy2(path, f"{HOME}/{name}.part", follow_symlinks=False)
                    os.replace(f"{HOME}/{name}.part", f"{HOME}/{name}")

    def one(path):
        name = os.path.basename(path)[:-5]
        if isinstance(state.get(name), list):
            return state[name]
        title = urllib.parse.unquote(name)
        try:
            with open(path) as f:
                about = json.load(f)
            folders = [os.path.normpath(f"{HOME}/{'outside' if c['path'].startswith('/') else ''}/{c['path']}") for c in about["checkouts"]]
            if any(not x.startswith(f"{HOME}/") for x in folders):
                raise ValueError("it leads out of my home")
            if state.get(name) == "doing":  # it was ended in the middle of this one, so what there is of it is only mine
                for x in folders:
                    shutil.rmtree(x, ignore_errors=True)
            elif os.path.isdir(folders[0]) and (os.path.exists(f"{folders[0]}/.git") or os.path.exists(f"{folders[0]}/HEAD")):
                return mark(name, []) or []
            mark(name, "doing")
            missing = again(about, f"{path[:-5]}.bundle", HOME, others)
        except (ValueError, LookupError, TypeError, AttributeError, OSError) as e:
            missing = [f"{type(e).__name__}: {e}"]
        mark(name, missing)
        say(f"{title}{'' if not missing else ': NOT whole: ' + '; '.join(missing)[:600]}")
        return missing

    todo = [x for x in lists(source) if was_there(os.path.relpath(x, source))]
    far = [x for x in todo if not alone(x)]
    with concurrent.futures.ThreadPoolExecutor(6) as several:
        wrong = [bool(x) for x in several.map(one, far)]
    wrong += [bool(one(x)) for x in todo if x not in far]
    say(f"{sum(wrong)} of {len(wrong)} are not whole. What is missing may still be in {source}/{MADE}" if any(wrong) else "all of it")


def alone(path):
    """Has it no remote? Then it may be a clone of another folder there, so that one comes first."""
    with contextlib.suppress(OSError, ValueError, LookupError, TypeError, AttributeError), open(path) as f:
        return not any(map(elsewhere, json.load(f)["remotes"].values()))
    return True


def lists(source):
    """That of every repository. (Not with a glob: it passes over names with a dot in front, and .cache/claude-ptc has one.)"""
    with contextlib.suppress(FileNotFoundError):
        return [f"{source}/{MADE}/{x}" for x in sorted(os.listdir(f"{source}/{MADE}")) if x.endswith(".json")]
    return []


def earlier():
    return [x for x in (f"{KEPT}.1", f"{KEPT}.2") if os.path.isdir(x)]


def restore(to, source=KEPT):
    """The folders again: every checkout from its remote, with what only the spare had, and the loose files. What was
    deleted there comes into a folder of its own. Returns how many repositories are not whole."""
    if os.path.isdir(to) and os.listdir(to):
        sys.exit(f"{to} has something in it. Give a folder that is new or empty")
    if not any(os.path.isdir(f"{source}/{x}") for x in (*TOPS, MADE)):
        sys.exit(f"nothing is kept in {source}")
    if source == KEPT and earlier():
        print("From the newest machine there. For an earlier one, give its folder as well:", *earlier())
    has, apart, wrong = listed(source), f"{to}/deleted-there", 0
    into = lambda name: apart if name in has and has[name][2] < has.get(ALL, [0, 0, 0])[2] else to  # (one that isn't in the list just came: its fetch was cut off)
    for top in TOPS:
        for folder, _, files in os.walk(f"{source}/{top}"):
            for path in (f"{folder}/{f}" for f in files):
                name = os.path.relpath(path, source)
                os.makedirs(os.path.dirname(f"{into(name)}/{name}"), exist_ok=True)
                shutil.copy2(path, f"{into(name)}/{name}", follow_symlinks=False)

    others = []
    for path in sorted(lists(source), key=lambda x: (alone(x), x)):
        where = into(os.path.relpath(path, source))
        print(urllib.parse.unquote(os.path.basename(path)[:-5]) + " (deleted there)" * (where == apart), flush=True)
        try:
            with open(path) as f:
                missing = again(json.load(f), f"{path[:-5]}.bundle", where, others)
        except (ValueError, LookupError, TypeError, AttributeError, OSError) as e:
            missing = [f"{type(e).__name__}: {e}"]
        for x in missing:
            print("  NOT whole:", re.sub(r"[^ -~]", "?", x))
        wrong += bool(missing)
    if os.path.isdir(apart):
        print(f"what was deleted there in the last 30 days is in {apart}")
    print(f"{wrong} of them are not whole. What is missing may still be in {source}/{MADE}" if wrong else "all of it")
    return wrong


def listed(source=KEPT):
    try:
        with open(f"{source}/list.json") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


def show():
    if not (has := {n: x for n, x in listed().items() if n != ALL}):
        return print("nothing yet")
    kinds = {"repositories": [x for n, x in has.items() if n.startswith(f"{MADE}/")], "chats": [x for n, x in has.items() if is_chat(n)],
             "loose files": [x for n, x in has.items() if not n.startswith((*CHATS, MADE))]}
    for kind, files in kinds.items():
        print(f"{kind}: {len(files)} files, {sum(x[0] for x in files) / 1e6:.1f} MB")
    print("in", KEPT, *(f"\nthose of an earlier machine there: {x}" for x in earlier()))


if __name__ == "__main__":
    go_on(f"{HOME}/{LAST}") if sys.argv[1:] == ["again"] else there()
