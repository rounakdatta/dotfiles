#!/usr/bin/env python3
"""Keeps folders of notes the same on two computers while agents write in them on both.

Agents write in the live folder. Git never does: it works on a copy beside it, and a merged note takes
the live one's place in one move. What was there is looked at again a little later: an agent may have
written in it just then (Notes.late). Lines that both sides added are all kept. What the live folder
held when we last looked is kept too (Seen), because without it nothing could tell "added there" from
"deleted here". One note that can't be read or written is left out and named (Notes.wrong); the others
go on.

Only one side talks to the other (lend.py). There, `lend-notes` waits for its questions on stdin for as
long as the connection stands, so that it remembers which notes it changed a moment ago.
"""
import contextlib, ctypes, fcntl, glob, os, re, stat, subprocess, sys, tempfile, time

LIVE = os.path.expanduser("~/.claude/projects")
KEPT = os.path.expanduser(os.environ.get("LEND_KEPT", "~/.local/share/lend"))
FOLDERS = ("-personal", "-work")  # those of my projects; the rest are experiments
LARGEST = 1 << 20  # what is longer is no note
OPEN = 200  # so many of the files that we took away are looked at again, at once
# (What comes from the other side is text, never a link to a file here or a program to run.)
SAFE = {"core.symlinks": "false", "core.hooksPath": "/dev/null", "submodule.recurse": "false", "transfer.fsckObjects": "true"}
ENV = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null", "GIT_CONFIG_COUNT": str(len(SAFE)),
       **{f"GIT_CONFIG_{x}_{i}": kv[x == "VALUE"] for i, kv in enumerate(SAFE.items()) for x in ("KEY", "VALUE")},
       **{f"GIT_{who}_{what}": v for who in ("AUTHOR", "COMMITTER") for what, v in (("NAME", "notes"), ("EMAIL", "notes@example.com"))}}
BYTES = {"encoding": "utf8", "errors": "surrogateescape"}  # (so that what isn't UTF-8 comes out as it went in)


def git(folder, *args):
    return subprocess.run(["git", "-C", folder, *args], capture_output=True, env=ENV, **BYTES)


def held(fd):
    """What is in an open file, without zero bytes: with one, git takes it for no text and keeps only one side's lines."""
    s = os.fstat(fd)
    if not stat.S_ISREG(s.st_mode) or s.st_size > LARGEST:
        raise ValueError("not a file, or over 1 MB, so it is no note")
    os.lseek(fd, 0, os.SEEK_SET)
    with open(fd, newline="", closefd=False, **BYTES) as f:
        return f.read().replace("\0", "")


def text(path):
    """What is in it. None: there is none."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    try:
        return held(fd)
    finally:
        os.close(fd)


def calm(read):
    """What `read` gives once it holds still. False: someone is writing, so later."""
    first = read()
    time.sleep(.004)
    return first if first and first == read() and not re.search("[\udc80-\udcff]", first) else False  # (those: cut within a letter)


def steady(path):
    """What is in a note once it holds still. None: there is none. False: someone is writing, so later."""
    first = text(path)
    if first is None:
        return None
    with contextlib.suppress(FileNotFoundError):  # (being replaced)
        if first and time.time() - os.stat(path).st_mtime > 2:
            return first
        return calm(lambda: text(path))
    return False


def stamp(path):
    try:
        s = os.stat(path)
        return s.st_mtime_ns, s.st_size, s.st_ino
    except FileNotFoundError:
        return None


def swap(a, b):
    """Two files change places in one move, so that nothing which came to either of them a moment ago is written over."""
    if ctypes.CDLL(None, use_errno=True).renameat2(-100, os.fsencode(a), -100, os.fsencode(b), 2):  # (from here; RENAME_EXCHANGE)
        raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()), b)


def put(path, content):
    new = f"{os.path.dirname(path)}/.{os.path.basename(path)}.new"
    try:
        with open(new, "w", newline="", **BYTES) as f:
            f.write(content)
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(new)
        raise
    return new


def union(base, mine, theirs):
    with tempfile.TemporaryDirectory() as t:
        for name, content in zip("mbt", (mine, base, theirs)):
            with open(f"{t}/{name}", "w", newline="", **BYTES) as f:
                f.write(content)
        done = subprocess.run(["git", "merge-file", "--union", "-p", f"{t}/m", f"{t}/b", f"{t}/t"], capture_output=True, **BYTES)
    return done.stdout if done.returncode == 0 else f"{mine.rstrip()}\n{theirs}"  # (rather twice than not at all)


class Seen(dict):
    """What each live note held when we last looked. On disk as well, for after a restart."""

    def __init__(self, folder):
        super().__init__()
        self.folder = folder
        os.makedirs(folder, exist_ok=True)
        for f in os.listdir(folder):
            if f.endswith(".md"):
                with contextlib.suppress(OSError, ValueError):  # (not known, then: nothing is lost by that)
                    super().__setitem__(f, text(f"{folder}/{f}"))

    def __setitem__(self, name, content):
        if self.get(name) != content:
            os.replace(put(f"{self.folder}/{name}", content), f"{self.folder}/{name}")
        super().__setitem__(name, content)

    def drop(self, name):
        if self.pop(name, None) is not None:
            with contextlib.suppress(FileNotFoundError):
                os.remove(f"{self.folder}/{name}")


class Notes:
    def __init__(self, live, kept):
        self.live, self.copy, self.kept = live, f"{kept}/copy", kept
        self.seen = None
        self.still = {}  # name -> how both files looked when they were last the same
        self.gave = {}  # name -> [(before, after, when)]: what we wrote into a live note a moment ago
        self.taken = {}  # name -> [[file, what we know to be in it, when]]: the live notes that had to go for that
        self.saved = 0  # times a writer still had the old note in hand, and nothing was lost
        self.newest, self.changed = "", True  # the copy's newest commit, and whether it misses something
        self.wrong = []  # what did not work this time

    def ready(self):
        """All its folders are there. (A project may be deleted with its notes at any time.)"""
        os.makedirs(self.live, exist_ok=True)
        if self.seen is None:
            os.makedirs(self.copy, exist_ok=True)
            self.git("init", "-qb", "main")
            for path, content in ((".gitattributes", "*.md merge=union\n"), (".git/info/exclude", ".*.new\n")):
                os.makedirs(os.path.dirname(f"{self.copy}/{path}"), exist_ok=True)
                with open(f"{self.copy}/{path}", "w") as f:
                    f.write(content)
            self.seen = Seen(f"{self.kept}/seen")

    def git(self, *args):
        done = git(self.copy, *args)
        if done.returncode:
            raise ValueError(f"git {args[0]}: {(done.stderr or done.stdout).strip()[-200:]}")
        return done.stdout.strip()

    def names(self, folder):
        return {f.name for f in os.scandir(folder) if f.name.endswith(".md") and f.name[0] != "." and f.is_file(follow_symlinks=False)}

    def exchange(self):
        """The live folder and the copy take each other's changes."""
        live, self.taken = self.names(self.live), {f: files for f, files in self.taken.items() if files}
        if not live and len(self.seen) > 1:  # all of them at once: the folder went, and not each note in it, so they come back
            for f in list(self.seen):
                self.seen.drop(f)
        for f in sorted(live | self.names(self.copy) | set(self.seen) | set(self.taken)):
            try:
                self.one(f, f"{self.live}/{f}", f"{self.copy}/{f}")
            except (OSError, ValueError) as e:
                self.wrong.append(f"{f}: {getattr(e, 'strerror', None) or e}")

    def one(self, f, here, kept):
        looks = stamp(here), stamp(kept)
        if None not in looks and self.still.get(f) == looks and f not in self.gave and f not in self.taken:
            return
        live, late = steady(here), self.late(f)
        if live is False or sum(map(len, self.taken.values())) >= OPEN:  # (later, then)
            return
        mine = live
        for before, now, _ in late:
            mine = now if mine is None else union(before, mine, now)
        theirs, base = text(kept), self.old_in_hand(f, live, self.seen.get(f))
        if mine == theirs == live:
            if mine is None:  # deleted on both sides
                self.seen.drop(f)
            else:
                self.seen[f] = mine
            if None not in looks and time.time() - max(looks[0][0], looks[1][0]) / 1e9 > .1:
                self.still[f] = looks
        else:
            self.settle(f, here, kept, live, theirs, self.both(mine, theirs, base))
        for _, now, x in late:
            x[1] = now  # (from here on the copy has it)
        if f in self.gave:  # (each counts for a minute, and for one look at least, however late that comes)
            self.gave[f] = [x for x in self.gave[f] if time.time() - x[2] < 60]
            if not self.gave[f]:
                del self.gave[f]

    def both(self, mine, theirs, base):
        """What the note is to be, from what each side made of it. None: it goes."""
        if mine == theirs:
            return mine
        if mine is None:
            return None if theirs == base else theirs  # deleted here; stays if the others wrote in it since
        if theirs is None:
            return mine if mine != base else None
        if mine == base:
            return theirs
        if theirs == base:
            return mine
        return union(base or "", theirs, mine)

    def late(self, f):
        """What agents wrote into the files that we took away: they had one open, or were quicker by a moment. [(what they had, what they made of it, which file)]"""
        found = []
        for x in list(self.taken.get(f, [])):
            file, before, when = x
            try:
                now = held(file.fileno())
                if now != before:
                    now = calm(lambda: held(file.fileno()))
            except (OSError, ValueError):  # (that is said once, and then nobody looks at it any more)
                file.close(), self.taken[f].remove(x)
                raise
            if now and now != before:
                found.append((self.old_in_hand(f, now, before, still_there=True), now, x))
            elif time.time() - when > (10 if now else 60):  # (False: still at it)
                file.close(), self.taken[f].remove(x)
        return found

    def old_in_hand(self, f, mine, base, still_there=False):
        """A writer reads a note, thinks, and writes it back whole. If we changed it in between, what we
        brought is gone from it: then the note to compare with is the one from before."""
        gave, has = self.gave.get(f, []), set((mine or "").split("\n"))
        for i, (before, after, _) in enumerate(gave):
            brought = set(after.split("\n")) - set(before.split("\n"))
            if mine is not None and brought and not brought & has:
                base = before
                if not still_there:  # (what we brought is in the live note all the same)
                    del gave[i:]
                self.saved += 1
                break
        return base

    def settle(self, f, here, kept, live, theirs, new):
        if new is None:
            if theirs is not None:
                os.remove(kept)
            if live is not None:
                self.give(f, here, live, None)
            self.seen.drop(f)
            self.changed = True
            return
        if new != theirs:
            os.replace(put(kept, new), kept)
            self.changed = True
        if new == live or not self.give(f, here, live, new):  # (not: the copy has it all, next time)
            if live is not None:
                self.seen[f] = live
            return
        self.seen[f] = new
        self.gave.setdefault(f, []).append((live or "", new, time.time()))

    def give(self, f, here, live, new):
        """`new` comes in the live note's place (None: it goes), whatever is there by now. False: somebody made or deleted it just then."""
        away = f"{os.path.dirname(here)}/.{f}.new"
        try:
            if new is None:
                os.rename(here, away)
            else:
                put(here, new)
                swap(away, here) if live is not None else os.link(away, here)
            if live is not None:
                self.taken.setdefault(f, []).append([open(away, "rb"), live, time.time()])
        except (FileNotFoundError, FileExistsError):
            return False
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.remove(away)
        return True

    def take(self):
        """The live folder's changes go into the copy, as a commit. Returns the newest one ("": there is none)."""
        self.wrong = []
        try:
            for lock in glob.glob(f"{self.copy}/.git/*.lock") + glob.glob(f"{self.copy}/.git/refs/**/*.lock", recursive=True):
                if (looks := stamp(lock)) and time.time() - looks[0] / 1e9 > 60:  # (a git that was killed left it, and every later one stops at it)
                    os.remove(lock)
            self.ready()
            self.exchange()
            if self.changed:  # (git is slow on a busy computer, and mostly nothing has)
                self.git("add", "-A")
                if git(self.copy, "diff", "--cached", "--quiet").returncode or os.path.exists(f"{self.copy}/.git/MERGE_HEAD"):
                    self.git("commit", "-qm", "notes")
                self.newest = self.git("rev-parse", "-q", "--verify", "HEAD")
                self.changed = False
        except (OSError, ValueError) as e:  # (the next time does it all)
            self.wrong.append(str(e))
        return self.newest

    def merge(self, ref):
        """The other side's come in."""
        done = git(self.copy, "merge", "-q", "--no-edit", "--allow-unrelated-histories", ref)
        if done.returncode:  # one side deleted what the other wrote in: it stays, as it is still there
            git(self.copy, "add", "-A"), git(self.copy, "commit", "-qm", "both")
        self.changed = True
        newest = self.take()
        if git(self.copy, "merge-base", "--is-ancestor", ref, "HEAD").returncode:
            self.wrong.append(f"git merge: {(done.stderr or done.stdout).strip()[-200:]}")
        return newest


def folders():
    """name -> its live folder, for every project of mine that has notes here or in the copies."""
    root = os.path.expanduser("~").replace("/", "-")
    found = {os.path.basename(os.path.dirname(d)): d for d in glob.glob(f"{LIVE}/*/memory") if not os.path.islink(d)}
    found |= {n: f"{LIVE}/{n}/memory" for n in (os.listdir(f"{KEPT}/notes") if os.path.isdir(f"{KEPT}/notes") else [])}
    return {n: d for n, d in found.items() if any(n == root + x or n.startswith(root + x + "-") for x in FOLDERS)}


def notes(name):
    return Notes(f"{LIVE}/{name}/memory", f"{KEPT}/notes/{name}")


def serve():
    """`take` and `merge NAME…`, one a line; the answer is each folder's newest commit, `! …` for what did not work, then a dot."""
    os.makedirs(KEPT, exist_ok=True)
    only = open(f"{KEPT}/lock", "w")
    fcntl.flock(only, fcntl.LOCK_EX)  # (that of a connection which is gone may still be at it)
    mine = {}
    for line in sys.stdin:
        what, *names = line.split()
        for name in sorted(set(folders()) | set(names)) if what == "take" else names:
            if name not in mine:
                mine[name] = notes(name)
            print(name, mine[name].take() if what == "take" else mine[name].merge("from-home"))
            for x in mine[name].wrong[:20]:
                print("!", re.sub(r"[^ -~]", "?", f"{name}: {x}")[:400])
        print(".", flush=True)


if __name__ == "__main__":
    serve()
