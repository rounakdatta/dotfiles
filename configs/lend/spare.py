#!/usr/bin/env python3
"""What exists only on the other computer, kept here as well, so that losing that machine loses no work.

There, `lend-spare` says what that is, and home (lend.py) fetches what changed, once an hour:
  - of every git repository in TOPS one bundle: the commits that no remote has, and each checkout as it
    is now, with its changed and its new files (not whether they were staged, and not what git ignores).
    The rest is on the remotes;
  - the files there that are in no repository;
  - the chats. These go where they would be had they been here: they can go on here, and what reads the
    chats of this computer (the archive, the count of tokens) has them too.
What is gone there goes here after 30 days, a chat never.

  lend spare                what is kept here
  lend spare restore DIR    those folders again in DIR, from this and the remotes
"""
import filecmp, hashlib, json, os, re, shlex, shutil, subprocess, sys, tempfile, time

HOME = os.path.expanduser("~")
TOPS = ("work", ".cache/claude-ptc")  # the notes on work name files in the second
CHATS = {".claude/projects": re.compile(r"-home-rounak-work[^/]*/.+\.jsonl"), ".codex/sessions": re.compile(r".+\.jsonl")}
MADE = ".local/share/lend/spare"  # there: the bundles
KEPT = f"{HOME}/.local/share/lend/from-there"
SKIP = {"node_modules", ".venv", "venv", "__pycache__", "target", ".terraform", ".next", ".gradle", ".direnv", ".git"}
BIG = 50 << 20  # larger files are not work
MOST = 10 << 30  # what all of it may take here (without the chats)
FREE = 20 << 30  # what stays free on this disk, whatever the other side has (of a small one, a tenth)
ENV = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null", "GIT_LITERAL_PATHSPECS": "1",
       **{f"GIT_{who}_{what}": v for who in ("AUTHOR", "COMMITTER")  # (the same again is the same commit)
          for what, v in (("NAME", "spare"), ("EMAIL", "spare@example.com"), ("DATE", "2000-01-01T00:00:00Z"))}}


def room(size=0):
    """May so much more come? (A full disk stops everything at home.)"""
    disk = shutil.disk_usage(HOME)
    return disk.free - size > min(FREE, disk.total // 10)


# -- there -----------------------------------------------------------------------------------------

def git(folder, *args, index=None, given=None):
    done = subprocess.run(["git", "-C", folder, *args], capture_output=True, input=given, env=ENV | ({"GIT_INDEX_FILE": index} if index else {}))
    if done.returncode:
        raise ValueError(f"git {args[0]} in {folder}: {done.stderr.decode(errors='replace').strip()[-200:]}")
    return done.stdout.decode(errors="surrogateescape").strip("\n")


def small(path):
    try:
        return os.lstat(path).st_size <= BIG
    except OSError:
        return True  # (deleted, which is a change too)


def look(top):
    """The checkouts in a folder, and the files that are in none."""
    checkouts, loose, todo = [], [], [(top, False)]
    while todo:
        folder, inside = todo.pop()
        try:
            found = sorted(os.scandir(folder), key=lambda e: e.name)
        except OSError:
            continue
        if any(e.name == ".git" for e in found):
            checkouts.append(folder)
            inside = True
        for e in found:
            if e.is_dir(follow_symlinks=False):
                todo += [(e.path, inside)] if e.name not in SKIP else []
            elif not inside and e.is_file(follow_symlinks=False) and small(e.path):
                loose.append(e.path)
    return checkouts, loose


def commit(folder, name="HEAD"):
    done = subprocess.run(["git", "-C", folder, "rev-parse", "-q", "--verify", f"{name}^{{commit}}"], capture_output=True, text=True, env=ENV)
    return done.stdout.strip()  # nothing: there is none


def now(copy, checkout, head):
    """A commit with the checkout as it is now, made in `copy`: the repository itself notices nothing."""
    own, index = f"{git(checkout, 'rev-parse', '--absolute-git-dir')}/index", f"{copy}/index"
    if os.path.exists(index):
        os.remove(index)
    if os.path.exists(own):
        shutil.copyfile(own, index)
    here = lambda *a, **given: git(checkout, "--git-dir", copy, "--work-tree", checkout, *a, index=index, **given)
    changed = {x for x in here("ls-files", "-z", "--modified", "--deleted", "--others", "--exclude-standard").split("\0")
               if x and x[-1] != "/" and small(f"{checkout}/{x}")}  # (with a slash: another checkout inside)
    if changed:
        here("add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul", given="\0".join(sorted(changed)).encode(errors="surrogateescape"))
    tree = here("write-tree")
    if head and tree == git(checkout, "rev-parse", "HEAD^{tree}"):
        return head
    return here("commit-tree", tree, *(["-p", head] if head else []), "-m", f"{checkout} as it was")


def bundle(repository, checkouts, made):
    """Makes the bundle of one repository. Says what it takes to have its checkouts again."""
    name = os.path.relpath(checkouts[0], HOME).replace("/", "--")
    remotes = (x.split() for x in git(repository, "remote", "-v").splitlines())
    about = {"bundle": f"{name}.bundle", "remotes": {x[0]: re.sub(r"//[^/@]*@", "//", x[1]) for x in remotes if x[2] == "(fetch)"}, "checkouts": []}
    with tempfile.TemporaryDirectory(dir=made) as copy:
        git(copy, "init", "-q", "--bare")
        with open(f"{copy}/objects/info/alternates", "w") as f:
            f.write(f"{repository}/objects\n")
        for f in ("shallow", "info/exclude"):
            if os.path.exists(f"{repository}/{f}"):
                shutil.copyfile(f"{repository}/{f}", f"{copy}/{f}")
        refs = dict(x.split() for x in git(repository, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads", "refs/remotes").splitlines())
        about["branches"] = {ref: x for ref, x in refs.items() if ref.startswith("refs/heads/")}
        refs |= {f"refs/stashes/{i}": x for i, x in enumerate(git(checkouts[0], "stash", "list", "--format=%H").splitlines())}
        for i, checkout in enumerate(checkouts):
            head = commit(checkout)
            refs[f"refs/now/{i}"] = is_now = now(copy, checkout, head)
            branch = subprocess.run(["git", "-C", checkout, "symbolic-ref", "-q", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
            about["checkouts"].append({"path": os.path.relpath(checkout, HOME), "branch": branch, "head": head, "now": is_now})
        lines = "".join(f"{refs[ref]} {ref}\n" for ref in sorted(refs))
        key, out = hashlib.sha256(lines.encode()).hexdigest(), f"{made}/{name}.bundle"
        try:
            with open(f"{out}.key") as f:
                if f.read() == key:
                    return about
        except FileNotFoundError:
            pass
        with open(f"{copy}/packed-refs", "w") as f:
            f.write("# pack-refs with: sorted \n" + lines)
        try:
            git(copy, "-c", "pack.threads=1", "bundle", "create", f"{copy}/new", "--branches", "--glob=refs/stashes/*", "--glob=refs/now/*", "--not", "--remotes")
            if not os.path.exists(out) or not filecmp.cmp(f"{copy}/new", out, shallow=False):
                os.replace(f"{copy}/new", out)
        except ValueError as e:
            if "empty bundle" not in str(e):
                raise
            if os.path.exists(out):  # the remotes have it all by now
                os.remove(out)
        with open(f"{out}.key", "w") as f:
            f.write(key)
    return about


def there():
    """Prints every file that home should have, with its size and time, and what could not be kept."""
    made = f"{HOME}/{MADE}"
    os.makedirs(made, exist_ok=True)
    files, repositories = [], {}
    trouble = lambda *what: print(json.dumps({"trouble": " ".join(map(str, what))[:300]}))
    for top in TOPS:
        checkouts, loose = look(f"{HOME}/{top}")
        files += loose
        for checkout in checkouts:
            try:
                repository = os.path.realpath(git(checkout, "rev-parse", "--path-format=absolute", "--git-common-dir"))
                if repository not in repositories:  # (the main one comes first, and some may be elsewhere)
                    known = (x[9:] for x in git(checkout, "worktree", "list", "--porcelain").splitlines() if x.startswith("worktree "))
                    repositories[repository] = [x for x in known if os.path.exists(f"{x}/.git")] or [checkout]
            except ValueError as e:
                trouble(e)
    index = []
    for repository, checkouts in repositories.items():
        try:
            index.append(bundle(repository, checkouts, made))
        except (ValueError, OSError) as e:
            trouble(repository, e)
    current = {x["bundle"] for x in index}
    for f in os.listdir(made):
        if f.removesuffix(".key").endswith(".bundle") and f.removesuffix(".key") not in current and time.time() - os.stat(f"{made}/{f}").st_mtime > 86400:
            os.remove(f"{made}/{f}")
    with open(f"{made}/index.new", "w") as f:
        json.dump(index, f, indent=1)
    if not os.path.exists(f"{made}/index.json") or not filecmp.cmp(f"{made}/index.new", f"{made}/index.json", shallow=False):
        os.replace(f"{made}/index.new", f"{made}/index.json")
    files += [f"{made}/{f}" for f in os.listdir(made) if f.endswith((".bundle", "index.json"))]
    for root, fits in CHATS.items():
        files += [p for d, _, fs in os.walk(f"{HOME}/{root}") for f in fs if fits.fullmatch(os.path.relpath(p := f"{d}/{f}", f"{HOME}/{root}")) and not os.path.islink(p)]
    for path in files:
        try:
            s = os.stat(path)
            print(json.dumps([os.path.relpath(path, HOME), s.st_size, int(s.st_mtime)]))
        except FileNotFoundError:  # (gone meanwhile)
            pass
    print(json.dumps("all"))


# -- at home ---------------------------------------------------------------------------------------

def announced(line):
    """One file of the list from there: its name, size and time."""
    if not isinstance(line, list) or [type(x) for x in line] != [str, int, int] or not all(0 <= x < 1 << 40 for x in line[1:]):
        raise ValueError(f"not a file: {line!r:.100}")
    return line


def place(name):
    """Where a file from there goes, and whether it is a chat. The name is theirs, so nothing gets out of the folders meant for it."""
    if os.path.normpath(name) != name or any(ord(c) < 32 for c in name):
        raise ValueError(f"not a name for here: {name!r:.100}")
    for root, fits in CHATS.items():
        if name.startswith(f"{root}/") and fits.fullmatch(name[len(root) + 1:]):
            top, path, chat = f"{HOME}/{root}", f"{HOME}/{name}", True
            break
    else:
        if not name.startswith(tuple(f"{x}/" for x in (*TOPS, MADE))):
            raise ValueError(f"not a name for here: {name!r:.100}")
        top, path, chat = KEPT, f"{KEPT}/{name}", False
        if os.path.isdir(path) and not os.path.islink(path):  # a file is there now where a folder was,
            shutil.rmtree(path)
        up = path
        while (up := os.path.dirname(up)) != KEPT:  # or a folder where a file was
            if os.path.isfile(up):
                os.remove(up)
    if not f"{os.path.realpath(os.path.dirname(path))}/".startswith(f"{os.path.realpath(top)}/") or os.path.islink(path):
        raise ValueError(f"a link is in the way of {name}")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return path, chat


def has_it(name):
    """Is what came once still here? (A chat may have been deleted here, on purpose.)"""
    return name.startswith(tuple(CHATS)) or os.path.isfile(f"{KEPT}/{name}")


class Spare:
    """Home's half. `receive(command, file, most)` runs a command there and writes what it says into a file (lend.py)."""

    def __init__(self, receive):
        self.receive, self.list = receive, f"{KEPT}/list.json"
        self.came, self.trouble = 0, []  # bytes, and what could not be kept, last time

    def fetch(self):
        """Brings what changed. Returns how many files came."""
        os.makedirs(KEPT, exist_ok=True)
        try:
            with open(self.list) as f:
                has = json.load(f)  # name -> size, time, when it was last there
        except FileNotFoundError:
            has = {}
        self.came, self.trouble, files, start = 0, [], 0, time.time()
        try:
            with tempfile.TemporaryFile(dir=KEPT) as said:
                self.receive("nice -n 19 lend-spare", said, 64 << 20, 1800)
                said.seek(0)
                lines = [json.loads(x) for x in said]
            takes = sum(x[0] for n, x in has.items() if not n.startswith(tuple(CHATS)))
            for line in lines[:-1]:
                if isinstance(line, dict):
                    self.wrong(line.get("trouble"))
                    continue
                try:
                    name, size, changed = announced(line)
                    if name not in has or has[name][:2] != [size, changed] or not has_it(name):
                        if not room(size):
                            raise ConnectionError("this disk is nearly full, so nothing more is kept from there")
                        more = 0 if name.startswith(tuple(CHATS)) else size - has.get(name, [0])[0]
                        if takes + more > MOST:
                            raise ValueError(f"no room for {name}: the copy may take {MOST >> 30} GB")
                        self.bring(name, size, changed)
                        files, takes = files + 1, takes + more
                    has[name] = [size, changed, start]
                except ValueError as e:
                    if "No such file" not in str(e):  # (gone since it was listed: what was here stays)
                        self.wrong(e)
            if lines[-1:] == ["all"]:  # (cut off, it could seem that all the rest is gone there)
                for name in [n for n, x in has.items() if start - x[2] > 30 * 86400]:
                    if os.path.isfile(f"{KEPT}/{name}") and not name.startswith(tuple(CHATS)):
                        os.remove(f"{KEPT}/{name}")
                    del has[name]
        finally:
            with open(f"{self.list}.new", "w") as f:
                json.dump(has, f)
            os.replace(f"{self.list}.new", self.list)
        return files

    def wrong(self, what):
        self.trouble += [re.sub(r"[^ -~]", "?", str(what))[:300]] if len(self.trouble) < 20 else []

    def bring(self, name, size, changed):
        path, chat = place(name)
        if chat and os.path.exists(path):
            s = os.stat(path)
            if (s.st_size, int(s.st_mtime)) == (size, changed) or self.goes_on(name, path, s.st_size, size, changed):
                return
            path = f"{KEPT}/{name}"  # it went on in both places: both stay
            os.makedirs(os.path.dirname(path), exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=KEPT, delete=False) as f:
            try:
                self.came += self.receive(f"head -c {size} -- {shlex.quote(name)}", f, size)
                f.flush()
                os.utime(f.name, (changed, changed))
                os.replace(f.name, path)
            finally:
                if os.path.exists(f.name):
                    os.remove(f.name)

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
                os.utime(path, (changed, changed))
        return True


def restore(to):
    """The folders again: every checkout from its remote, with what only the spare had, and the loose files."""
    for top in TOPS:
        if os.path.isdir(f"{KEPT}/{top}"):
            shutil.copytree(f"{KEPT}/{top}", f"{to}/{top}", dirs_exist_ok=True)
    with open(f"{KEPT}/{MADE}/index.json") as f:
        index = json.load(f)
    for repository in index:
        first = f"{to}/{repository['checkouts'][0]['path']}"
        print(repository["checkouts"][0]["path"], flush=True)
        run = lambda folder, *a: subprocess.run(["git", "-C", folder, "-c", "transfer.fsckObjects=true", *a], check=True, stdout=subprocess.DEVNULL)
        try:
            os.makedirs(first, exist_ok=True)
            run(first, "init", "-q")
            for name, url in repository["remotes"].items():
                run(first, "remote", "add", name, url)
                run(first, "fetch", "-q", name)
            if os.path.exists(kept := f"{KEPT}/{MADE}/{repository['bundle']}"):
                run(first, "fetch", "-q", "--update-head-ok", kept, "+refs/*:refs/*")
            for branch, at in repository["branches"].items():
                if commit(first, at):
                    run(first, "update-ref", branch, at)
            for i in range(99, -1, -1):
                if stash := commit(first, f"refs/stashes/{i}"):
                    run(first, "stash", "store", "-m", f"stash {i}", stash)
            for c in repository["checkouts"]:
                path = f"{to}/{c['path']}"
                if path != first:
                    run(first, "worktree", "add", "-q", "--detach", "--no-checkout", path)
                run(path, "read-tree", "-u", "--reset", c["now"])
                if c["branch"]:
                    run(path, "symbolic-ref", "HEAD", f"refs/heads/{c['branch']}")
                else:
                    run(path, "update-ref", "--no-deref", "HEAD", c["head"])
                run(path, "reset", "-q") if c["head"] else run(path, "read-tree", "--empty")
        except (subprocess.CalledProcessError, OSError) as e:
            print("  not whole:", e)


def show():
    try:
        with open(f"{KEPT}/list.json") as f:
            has = json.load(f)
    except FileNotFoundError:
        return print("nothing yet")
    kinds = {"bundles": [x for n, x in has.items() if n.endswith(".bundle")], "chats": [x for n, x in has.items() if n.startswith(tuple(CHATS))]}
    kinds["loose files"] = [x for n, x in has.items() if not n.startswith((*CHATS, MADE))]
    for kind, files in kinds.items():
        print(f"{kind}: {len(files)}, {sum(x[0] for x in files) / 1e6:.1f} MB")
    print("in", KEPT)


if __name__ == "__main__":
    there()
