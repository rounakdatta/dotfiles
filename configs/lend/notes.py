#!/usr/bin/env python3
"""Keeps folders of notes the same on two computers while agents write in them on both.

Agents write in the live folder. Git never does: it works on a copy beside it, and a merged note goes
into the live folder in one move, only if nobody wrote in it meanwhile. Lines that both sides added are
all kept. What the live folder held when we last looked is kept too (Seen), because without it nothing
could tell "added there" from "deleted here".

Only one side talks to the other (lend.py). There, `lend-notes` waits for its questions on stdin for as
long as the connection stands, so that it remembers which notes it changed a moment ago.
"""
import glob, os, subprocess, sys, tempfile, time

LIVE = os.path.expanduser("~/.claude/projects")
KEPT = os.path.expanduser(os.environ.get("LEND_KEPT", "~/.local/share/lend"))
FOLDERS = ("-personal", "-work")  # those of my projects; the rest are experiments
# (What comes from the other side is text, never a link to a file here or a program to run.)
SAFE = {"core.symlinks": "false", "core.hooksPath": "/dev/null", "submodule.recurse": "false", "transfer.fsckObjects": "true"}
ENV = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null", "GIT_CONFIG_COUNT": str(len(SAFE)),
       **{f"GIT_CONFIG_{x}_{i}": kv[x == "VALUE"] for i, kv in enumerate(SAFE.items()) for x in ("KEY", "VALUE")},
       **{f"GIT_{who}_{what}": v for who in ("AUTHOR", "COMMITTER") for what, v in (("NAME", "notes"), ("EMAIL", "notes@example.com"))}}


def git(folder, *args, **kw):
    return subprocess.run(["git", "-C", folder, *args], capture_output=True, text=True, env=ENV, **kw)


def text(path):
    try:
        with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), encoding="utf8", newline="") as f:
            return f.read()
    except FileNotFoundError:
        return None


def steady(path):
    """What is in a note once it holds still. None: there is none. False: someone is writing, so later."""
    try:
        first = text(path)
        if first is None:
            return None
        if first and time.time() - os.stat(path).st_mtime > 2:
            return first
        time.sleep(.004)
        return first if first and first == text(path) else False
    except (UnicodeDecodeError, FileNotFoundError):
        return False


def stamp(path):
    try:
        s = os.stat(path)
        return s.st_mtime_ns, s.st_size, s.st_ino
    except FileNotFoundError:
        return None


def put(path, content):
    new = f"{os.path.dirname(path)}/.{os.path.basename(path)}.new"
    with open(new, "w", encoding="utf8", newline="") as f:
        f.write(content)
    return new


def union(base, mine, theirs):
    with tempfile.TemporaryDirectory() as t:
        for name, content in zip("mbt", (mine, base, theirs)):
            with open(f"{t}/{name}", "w", encoding="utf8", newline="") as f:
                f.write(content)
        return subprocess.run(["git", "merge-file", "--union", "-p", f"{t}/m", f"{t}/b", f"{t}/t"],
                              capture_output=True, text=True, encoding="utf8").stdout


class Seen(dict):
    """What each live note held when we last looked. On disk as well, for after a restart."""

    def __init__(self, folder):
        os.makedirs(folder, exist_ok=True)
        self.folder = folder
        super().__init__((f, text(f"{folder}/{f}")) for f in os.listdir(folder) if f.endswith(".md"))

    def __setitem__(self, name, content):
        if self.get(name) != content:
            os.replace(put(f"{self.folder}/{name}", content), f"{self.folder}/{name}")
        super().__setitem__(name, content)

    def drop(self, name):
        if self.pop(name, None) is not None:
            os.remove(f"{self.folder}/{name}")


class Notes:
    def __init__(self, live, kept):
        self.live, self.copy = live, f"{kept}/copy"
        os.makedirs(live, exist_ok=True)
        os.makedirs(self.copy, exist_ok=True)
        if not os.path.isdir(f"{self.copy}/.git"):
            git(self.copy, "init", "-qb", "main")
            with open(f"{self.copy}/.gitattributes", "w") as f:
                f.write("*.md merge=union\n")
        self.seen = Seen(f"{kept}/seen")
        self.still = {}  # name -> how both files looked when they were last the same
        self.gave = {}  # name -> [(before, after, when)]: what we wrote into a live note a moment ago
        self.saved = 0  # times a writer still had the old note in hand, and nothing was lost
        self.newest, self.changed = "", True  # the copy's newest commit, and whether it misses something

    def names(self, folder):
        return {f.name for f in os.scandir(folder) if f.name.endswith(".md") and f.name[0] != "." and f.is_file(follow_symlinks=False)}

    def exchange(self):
        """The live folder and the copy take each other's changes."""
        for f in sorted(self.names(self.live) | self.names(self.copy) | set(self.seen)):
            here, kept = f"{self.live}/{f}", f"{self.copy}/{f}"
            looks = stamp(here), stamp(kept)
            if None not in looks and self.still.get(f) == looks and f not in self.gave:
                continue
            mine = steady(here)
            if mine is False:
                continue
            theirs, base = text(kept), self.old_in_hand(f, mine, self.seen.get(f))
            if mine == theirs:
                self.seen[f] = mine
                if None not in looks and time.time() - max(looks[0][0], looks[1][0]) / 1e9 > .1:
                    self.still[f] = looks
                continue
            if mine is None:
                new = None if theirs == base else theirs  # deleted here; stays if the others wrote in it since
            elif theirs is None:
                new = mine if mine != base else None
            elif mine == base:
                new = theirs
            elif theirs == base:
                new = mine
            else:
                new = union(base or "", theirs, mine)
            self.settle(f, here, kept, mine, theirs, new)

    def old_in_hand(self, f, mine, base):
        """A writer reads a note, thinks, and writes it back whole. If we changed it in between, what we
        brought is gone from it: then the note to compare with is the one from before."""
        self.gave[f] = [x for x in self.gave.get(f, []) if time.time() - x[2] < 10]
        has = set((mine or "").split("\n"))
        for i, (before, after, _) in enumerate(self.gave[f]):
            brought = set(after.split("\n")) - set(before.split("\n"))
            if mine is not None and brought and not brought & has:
                base = before
                del self.gave[f][i:]
                self.saved += 1
                break
        if not self.gave[f]:
            del self.gave[f]
        return base

    def settle(self, f, here, kept, mine, theirs, new):
        if new is None:
            for path in (here, kept):
                if os.path.exists(path):
                    os.remove(path)
            self.seen.drop(f)
            self.changed = True
            return
        if new != theirs:
            os.replace(put(kept, new), kept)
            self.changed = True
        if new == mine:
            self.seen[f] = mine
            return
        ready = put(here, new)
        if text(here) == mine:
            os.replace(ready, here)
            self.seen[f] = new
            self.gave.setdefault(f, []).append((mine or "", new, time.time()))
        else:  # someone was quicker; the copy has it all, next time
            os.remove(ready)
            if mine is not None:
                self.seen[f] = mine

    def take(self):
        """The live folder's changes go into the copy, as a commit. Returns the newest one."""
        self.exchange()
        if self.changed:  # (git is slow on a busy computer, and mostly nothing has)
            git(self.copy, "add", "-A")
            git(self.copy, "commit", "-qm", "notes")
            self.newest = git(self.copy, "rev-parse", "-q", "--verify", "HEAD").stdout.strip()
            self.changed = False
        return self.newest

    def merge(self, ref):
        """The other side's come in."""
        if git(self.copy, "merge", "-q", "--no-edit", "--allow-unrelated-histories", ref).returncode:
            for line in git(self.copy, "-c", "core.quotePath=false", "status", "--porcelain").stdout.splitlines():
                if line[:2] in ("UD", "DU"):  # one side deleted what the other wrote in: it stays
                    git(self.copy, "add", "--", line[3:].strip('"'))
            git(self.copy, "add", "-A")
            git(self.copy, "commit", "-qm", "both")
        self.changed = True
        return self.take()


def folders():
    """name -> its live folder, for every project of mine that has notes here or in the copies."""
    root = os.path.expanduser("~").replace("/", "-")
    found = {os.path.basename(os.path.dirname(d)): d for d in glob.glob(f"{LIVE}/*/memory") if not os.path.islink(d)}
    found |= {n: f"{LIVE}/{n}/memory" for n in (os.listdir(f"{KEPT}/notes") if os.path.isdir(f"{KEPT}/notes") else [])}
    return {n: d for n, d in found.items() if any(n == root + x or n.startswith(root + x + "-") for x in FOLDERS)}


def notes(name):
    return Notes(f"{LIVE}/{name}/memory", f"{KEPT}/notes/{name}")


def serve():
    """`take` and `merge NAME…`, one a line; the answer is each folder's newest commit, then a dot."""
    mine = {}
    for line in sys.stdin:
        what, *names = line.split()
        for name in sorted(set(folders()) | set(names)) if what == "take" else names:
            if name not in mine:
                mine[name] = notes(name)
            print(name, mine[name].take() if what == "take" else mine[name].merge("from-home"))
        print(".", flush=True)


if __name__ == "__main__":
    serve()
