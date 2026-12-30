#!/usr/bin/env python3
"""Keeps folders of notes the same on two computers while agents write in them on both.

Agents write in the live folder. Git never does: beside it is a repository without files of its own (the
copy), whose commits the two computers give each other. Only what is in a commit counts as the other
side's, so nothing that broke off halfway is ever taken for a change. A merged note takes the live one's
place in one move. What was there is looked at again a little later: an agent may have written in it just
then (Notes.late). Lines that both sides added are all kept.

What the live folder held when we last looked is kept too (Seen), because without it nothing could tell
"added there" from "deleted here". It is written after the commit it goes with, and says nothing if that
one is gone, or if the live folder is another one by now: then whatever is on either side stays. One note
that can't be read or written is left out and named (Notes.wrong); the others go on.

So a folder that goes as a whole comes back, with all its notes. To be rid of it for good, delete its
copy (KEPT/notes/NAME) as well, on both computers.

Only one side talks to the other (lend.py). There, `lend-notes` waits for its questions on stdin for as
long as the connection stands.
"""
import contextlib, ctypes, errno, fcntl, glob, json, os, re, shutil, stat, subprocess, sys, tempfile, time

LIVE = os.path.expanduser("~/.claude/projects")
KEPT = os.path.expanduser(os.environ.get("LEND_KEPT", "~/.local/share/lend"))
FOLDERS = ("-personal", "-work")  # those of my projects; the rest are experiments
LARGEST = 1 << 20  # what is longer is no note
OPEN = 200  # so many of the files that we took away are looked at again, at once
REMEMBERED = 3600  # for so long we know what was in a note before we wrote in it: somebody may still have that one in hand
MARK = "user.lend"  # what tells a live folder from a later one of its name
# (What comes from the other side is text, never a link to a file here or a program to run.)
SAFE = {"core.symlinks": "false", "core.hooksPath": "/dev/null", "submodule.recurse": "false", "transfer.fsckObjects": "true"}
ENV = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null", "GIT_CONFIG_COUNT": str(len(SAFE)),
       **{f"GIT_CONFIG_{x}_{i}": kv[x == "VALUE"] for i, kv in enumerate(SAFE.items()) for x in ("KEY", "VALUE")},
       **{f"GIT_{who}_{what}": v for who in ("AUTHOR", "COMMITTER") for what, v in (("NAME", "notes"), ("EMAIL", "notes@example.com"))}}
BYTES = {"encoding": "utf8", "errors": "surrogateescape"}  # (so that what isn't UTF-8 comes out as it went in)


def git(folder, *args, given="", plain=False):
    done = subprocess.run(["git", "-C", folder, *args], input=given.encode(**BYTES), capture_output=True, env=ENV)
    if done.returncode < 0:  # (when there is too little memory, say. That tells us nothing about the repository, nor whether it was done)
        raise ChildProcessError(errno.ECHILD, f"git {args[0]} was killed")
    done.stdout, done.stderr = done.stdout if plain else done.stdout.decode(**BYTES), done.stderr.decode(errors="replace")
    return done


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
    """What is in a note once it holds still. None: there is none. False: someone is writing, so later. Nothing: it has been empty for a minute."""
    first = text(path)
    if first is None:
        return None
    with contextlib.suppress(FileNotFoundError):  # (being replaced)
        if time.time() - os.stat(path).st_mtime > (2 if first else 60):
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


def beside(path):
    """A name for a new file, with nothing there. (What one that was killed left may be the note itself under a second name: to write in it is
    to write in the note, and to give the note that name does nothing.)"""
    new = f"{os.path.dirname(path)}/.{os.path.basename(path)}.new"
    with contextlib.suppress(FileNotFoundError):
        os.remove(new)
    return new


def force(path):
    """What is in it is on the disk, too, and not only on its way there."""
    with contextlib.suppress(FileNotFoundError):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def put(path, content, sure=False):
    """A new file beside it with this. `sure`: it is on the disk, too."""
    new = beside(path)
    try:
        with open(new, "x", newline="", **BYTES) as f:
            f.write(content)
        if sure:
            force(new)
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
        done = git(t, "merge-file", "--union", "-p", "m", "b", "t")
    return done.stdout if done.returncode == 0 else f"{mine.rstrip()}\n{theirs}"  # (rather twice than not at all)


def words(text):
    """The lines of a note that say something. (``` or --- are in many.)"""
    return {x.strip() for x in text.split("\n") if re.search(r"\w", x)}


def alike(a, b):
    """Is it the same line in other words? So it is in an index, if both lead to the same note, or if one goes on where the other ends. (Two others that differ in a word can be two things.)"""
    links = [re.findall(r"\]\(([^)]+)\)", x) for x in (a, b)]
    return links[0] == links[1] != [] or a in b or b in a and len(b.split()) > 3


class Seen(dict):
    """What each live note held when we last looked. On disk as well, for after a restart: there it is never ahead of
    the commit it goes with, whose number is in `.at`. In `.mark` is which live folder it was, in `.gave` Notes.gave."""

    def __init__(self, folder, known):
        super().__init__()
        self.folder, self.new, self.had = folder, set(), {}
        if not known(self.about("at")):
            shutil.rmtree(folder, ignore_errors=True)
            self.had = {}
        os.makedirs(folder, exist_ok=True)
        for f in os.listdir(folder):
            if f.endswith(".md"):
                with contextlib.suppress(OSError, ValueError):  # (not known, then: nothing is lost by that)
                    super().__setitem__(f, text(f"{folder}/{f}"))
        self.mark = self.about("mark")

    def about(self, what):
        with contextlib.suppress(OSError, ValueError), open(f"{self.folder}/.{what}", newline="", **BYTES) as f:
            self.had[what] = f.read().replace("\0", "")  # (a hard reset may leave nothing but zero bytes)
        return self.had.get(what, "")

    def __setitem__(self, name, content):
        if self.get(name) != content:
            self.new.add(name)
        super().__setitem__(name, content)

    def drop(self, name):
        if self.pop(name, None) is not None:
            self.new.add(name)

    def forget(self):
        for name in list(self):
            self.drop(name)

    def save(self, commit, gave):
        for what, now in (("at", commit), ("mark", self.mark), ("gave", json.dumps(gave))):
            if self.had.get(what) != now:
                os.replace(put(f"{self.folder}/.{what}", now), f"{self.folder}/.{what}")
                self.had[what] = now
        for name in list(self.new):
            path = f"{self.folder}/{name}"
            if name in self:
                os.replace(put(path, self[name]), path)
            else:
                with contextlib.suppress(FileNotFoundError):
                    os.remove(path)
            self.new.discard(name)


class Notes:
    def __init__(self, live, kept):
        self.live, self.kept, self.copy = live, kept, f"{kept}/copy"
        self.newest = ""  # the copy's newest commit
        self.blobs, self.theirs = {}, {}  # name -> which blob is in it (None: that is still to be written), and its text
        self.changed = False  # these two are ahead of it
        self.points = 0  # how often it got a new one
        self.seen = None
        self.still = {}  # name -> how the live note looked, and which blob it was, when the two were last the same
        self.gave = {}  # name -> [(what was in it, when)]: the live notes that we wrote in a while ago
        self.taken = {}  # name -> [[file, what we know to be in it, when]]: those that we took away a moment ago, still open
        self.saved = 0  # times a writer still had the old note in hand, and nothing was lost
        self.wrong = []  # what did not work this time

    def git(self, *args, given=""):
        done = git(self.copy, *args, given=given)
        if done.returncode:
            raise ValueError(f"git {args[0]}: {(done.stderr or done.stdout).strip()[-200:]}")
        return done.stdout.strip("\n")

    def ready(self):
        """Both folders are there. (A project may be deleted with its notes at any time, and so may the copy.)"""
        os.makedirs(self.live, exist_ok=True)
        if self.seen is None or not os.path.exists(f"{self.copy}/HEAD"):
            self.begin()
        mark = self.mark()
        if mark != self.seen.mark:  # another folder than last time, so nothing was deleted in it
            self.seen.forget()
        if not mark:
            with contextlib.suppress(OSError):  # (not every disk can do that)
                os.setxattr(self.live, MARK, os.urandom(8).hex().encode())
        self.seen.mark = self.mark()

    def mark(self):
        try:
            return os.getxattr(self.live, MARK).decode(errors="replace")
        except OSError as e:
            if e.errno not in (errno.ENODATA, errno.ENOTSUP, errno.ENOENT):
                raise
            return ""

    def begin(self):
        """Reads the copy, or makes one. What a hard reset left of it may not be readable: then it begins anew, and the notes themselves are still here."""
        for last in (False, True):
            if not os.path.exists(f"{self.copy}/HEAD"):
                if os.path.exists(self.copy):
                    self.aside("it has no HEAD")
                new = f"{self.copy}.new"
                shutil.rmtree(new, ignore_errors=True), os.makedirs(new)
                for args in (["init", "-q", "--bare", "-b", "main"], ["config", "core.fsync", "all"]):
                    if (done := git(new, *args)).returncode:
                        raise ValueError(f"git {args[0]}: {done.stderr.strip()[-200:]}")
                os.makedirs(f"{new}/info", exist_ok=True)
                with open(f"{new}/info/attributes", "w") as f:
                    f.write("*.md merge=union\n")
                os.rename(new, self.copy)
            self.unlock(60 if self.newest else 0)  # (when we just start, no git of ours is at work)
            self.blobs, self.theirs, self.still, self.changed = {}, {}, {}, False
            try:
                self.read()
                break
            except ValueError as e:
                if last or not self.damaged():
                    raise
                self.aside(str(e))
        self.seen = Seen(f"{self.copy}/seen", lambda at: at and self.newest and not git(self.copy, "merge-base", "--is-ancestor", at, self.newest).returncode)
        with contextlib.suppress(ValueError):
            self.gave = {f: [x for x in gave if time.time() - x[1] < REMEMBERED] for f, gave in json.loads(self.seen.about("gave") or "{}").items()} | self.gave
        self.tidy()

    def tidy(self):
        with contextlib.suppress(OSError):  # (it can wait)
            git(self.copy, "gc", "--auto", "-q")

    def damaged(self):
        done = git(self.copy, "fsck", "--no-dangling", "--no-progress")
        return done.returncode and (done.stderr or "git fsck")

    def aside(self, why):
        self.wrong.append(f"what is kept here is damaged, so it begins anew: {why.strip()[-200:]}")
        shutil.rmtree(f"{self.copy}.broken", ignore_errors=True), os.rename(self.copy, f"{self.copy}.broken")
        self.seen = None

    def check(self):
        """One side could not give the other its commits. If ours are damaged, however old, we begin anew."""
        self.wrong = []
        try:
            self.ready()
            if why := self.damaged():
                self.aside(why)
        except (OSError, ValueError) as e:
            self.fails(e)
        return self.newest

    def fails(self, e, what=""):
        """Next time it goes on from what is on the disk, as after a start: what we know by heart may be half of it."""
        self.wrong.append(f"{what}{e}")
        self.seen = None

    def unlock(self, older):
        """A git that was killed leaves its lock, and every later one stops at it."""
        for lock in (x for where in ("*", "objects/*", "refs/**/*") for x in glob.glob(f"{self.copy}/{where}.lock", recursive=True)):
            if (looks := stamp(lock)) and time.time() - looks[0] / 1e9 > older:
                with contextlib.suppress(FileNotFoundError):
                    os.remove(lock)

    def read(self):
        """What the copy's newest commit has. (Only notes: whatever else the other side put there leads nowhere.)"""
        self.newest = git(self.copy, "rev-parse", "-q", "--verify", "refs/heads/main^{commit}").stdout.strip()
        if not self.newest and git(self.copy, "show-ref", "--exists", "refs/heads/main").returncode != 2:
            raise ValueError("its newest commit is gone")
        blobs, new = {}, {}
        for line in self.git("ls-tree", "-lz", self.newest).split("\0") if self.newest else ():
            about, _, name = line.partition("\t")
            if re.match("100(644|755) blob ", about) and self.fits(name):
                blobs[name] = about.split()[2]
                if self.blobs.get(name) != blobs[name] and int(about.split()[3]) <= LARGEST:
                    new[name] = None
        if new:
            done, at = git(self.copy, "cat-file", "--batch", given="".join(f"{blobs[f]}\n" for f in new), plain=True), 0
            for f in new:
                about, _, _ = done.stdout[at:at + 200].partition(b"\n")
                if not re.fullmatch(rb"[0-9a-f]+ blob \d+", about):
                    raise ValueError(f"{f} can't be read: {about.decode(errors='replace')[:200] or done.stderr[:200]}")
                start = at + len(about) + 1
                at = start + int(about.split()[2]) + 1
                new[f] = done.stdout[start:at - 1].decode(**BYTES).replace("\0", "")
        self.theirs = {f: new[f] if f in new else self.theirs[f] for f in blobs if f in new or f in self.theirs and self.blobs.get(f) == blobs[f]}
        self.blobs = blobs

    def fits(self, name):
        return name.endswith(".md") and name[0] != "."

    def names(self, folder):
        return {f.name for f in os.scandir(folder) if self.fits(f.name) and f.is_file(follow_symlinks=False)}

    def exchange(self):
        """The live folder and the copy take each other's changes."""
        live, self.taken = self.names(self.live), {f: files for f, files in self.taken.items() if files}
        if not live and len(self.seen) > 1:  # all of them at once: the folder went, and not each note in it, so they come back
            self.seen.forget()
        if set(self.seen) - live:  # some were deleted. Or the folder is just being deleted: then more of them are gone by now, or it is
            time.sleep(.05)
            if live - self.names(self.live) or self.mark() != self.seen.mark:
                return
        for f in sorted({*live, *self.blobs, *self.seen, *self.taken}):
            try:
                self.one(f, f"{self.live}/{f}")
            except (OSError, ValueError) as e:
                self.wrong.append(f"{f}: {getattr(e, 'strerror', None) or e}")

    def one(self, f, here):
        looks = stamp(here), self.blobs.get(f)
        if None not in looks and self.still.get(f) == looks and f not in self.gave and f not in self.taken:
            return
        live, late = steady(here), self.late(f)
        if live is False or sum(map(len, self.taken.values())) >= OPEN:  # (later, then)
            return
        if f in self.blobs and f not in self.theirs:
            raise ValueError("over 1 MB on the other side, so it is no note")
        if live and looks[0] and looks[0][1] > len(live.encode(**BYTES)):  # there are zero bytes in it, as a hard reset leaves them where a line was just coming
            self.give(f, here, live, live)
            return
        theirs, seen = self.theirs.get(f), self.seen.get(f)
        if live == "":  # its writer's disk was full, or it was killed: what was in it comes back
            if theirs is seen is None:
                return
            mine = base = seen
        else:
            mine, base = live, self.old_in_hand(f, live, seen)
        for before, now, _ in late:
            mine = now if mine is None else union(before, mine, now)
        new = self.both(mine, theirs, base)
        if new == theirs == live:
            if new is None:  # deleted on both sides
                self.seen.drop(f)
            else:
                self.seen[f] = new
            if None not in looks and time.time() - looks[0][0] / 1e9 > .1:
                self.still[f] = looks
        else:
            self.settle(f, here, live, theirs, new)
        for _, now, x in late:
            x[1] = now  # (from here on the copy has it)
        if f in self.gave:  # (each counts for one look at least, however late that comes)
            self.gave[f] = [x for x in self.gave[f][-50:] if time.time() - x[1] < REMEMBERED]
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
                found.append((self.old_in_hand(f, now, before), now, x))
            elif time.time() - when > (10 if now else 60):  # (False: still at it)
                file.close(), self.taken[f].remove(x)
        return found

    def old_in_hand(self, f, mine, base):
        """A writer reads a note, thinks, and writes it back whole. If we wrote in it in between, what we brought is gone from it: then the
        note to compare with is the one that they had read. The lines in which the two differ tell which one that was. What is said in other
        words by now they may have from either, but in the first minute rather from the older one: so nothing is lost, and at worst a line
        is there twice, once. (Who takes out what just came, and does more than that, sees it come back once. Who does no more than that
        means it, and so does who makes a note as it was before, or writes all of it anew. If all of the note came, that may be somebody
        who had not seen that there is one now: for ten minutes.)"""
        found, has, now = [], words(mine or ""), words(base or "")
        for before, when in self.gave.get(f, []) if mine is not None and mine != base else ():
            had, ago = words(before), time.time() - when
            if has in (had, now - (now - had - has)):
                return base
            both, differ = had & now, had ^ now
            again = {x for x in differ - has if any(alike(x, y) for y in has - had - now)}
            older, newer = ({x for x in differ - again if (x in has) == (x in those)} for those in (had, now))
            newer |= {x for x in again & now if ago > 60}
            if differ and len(older) + (ago < 60) > len(newer) and not any(len(x.split()) > 3 for x in newer & now & has) and (len(both & has) * 2 > len(both) if both else not newer and ago < 600):
                found.append((len(had - has), before))
        self.saved += bool(found)
        return min(reversed(found), key=lambda x: x[0])[1] if found else base  # (the newest of those from which the least is gone)

    def settle(self, f, here, live, theirs, new):
        """Both get the new one."""
        if new != theirs:
            self.changed = True
            if new is None:
                del self.theirs[f], self.blobs[f]
            else:
                self.theirs[f], self.blobs[f] = new, None
        if new is None:
            if live is not None:
                self.give(f, here, live, None)
            return self.seen.drop(f)
        if new == live or not self.give(f, here, live, new):  # (not: the copy has it all, next time)
            if live:
                self.seen[f] = live
            return
        self.seen[f] = new
        self.gave.setdefault(f, []).append((live or "", time.time()))

    def give(self, f, here, live, new):
        """`new` comes in the live note's place (None: it goes), whatever is there by now. False: somebody made or deleted it just then."""
        try:
            away = beside(here) if new is None else put(here, new, sure=True)
            if new is None:
                os.rename(here, away)
            else:
                swap(away, here) if live is not None else os.link(away, here)
            if live is not None:
                self.taken.setdefault(f, []).append([open(away, "rb"), live, time.time()])
        except (FileNotFoundError, FileExistsError):
            return False
        finally:
            beside(here)  # (nothing is left there)
        return True

    def flush(self):
        """What we saw in the live folder is on its disk before we write down that we saw it. (Else a hard reset could take a line
        out of a note but not out of the copy, and that would look as if somebody had deleted it.)"""
        for path in (*(f"{self.live}/{f}" for f in self.seen.new if f in self.seen), self.live):
            force(path)

    def save(self):
        """What is new goes into a commit, and only then counts as seen. (If it can't, it is still in the live notes, and comes next time.)"""
        if self.changed or self.seen.new:
            self.flush()
        if self.changed:
            new, folder = [f for f, blob in self.blobs.items() if not blob], f"{self.copy}/new"
            shutil.rmtree(folder, ignore_errors=True), os.makedirs(folder)
            for i, f in enumerate(new):
                with open(f"{folder}/{i}", "w", newline="", **BYTES) as out:
                    out.write(self.theirs[f])
            self.blobs.update(zip(new, self.git("hash-object", "-w", "--no-filters", "--stdin-paths", given="".join(f"new/{i}\n" for i in range(len(new)))).split(), strict=True))
            shutil.rmtree(folder, ignore_errors=True)
            tree = self.git("mktree", "-z", given="".join(f"100644 blob {blob}\t{f}\0" for f, blob in self.blobs.items()))
            force(f"{self.copy}/objects/{tree[:2]}/{tree[2:]}")  # (of all these gits it is the one that doesn't look at core.fsync)
            if not self.newest or tree != self.git("rev-parse", f"{self.newest}^{{tree}}"):
                self.move(tree, self.newest)
            self.changed = False
        self.seen.save(self.newest, self.gave)

    def move(self, tree, *parents):
        self.point(self.git("commit-tree", tree, *(y for x in parents if x for y in ("-p", x)), "-m", "notes"))

    def point(self, commit):
        self.git("update-ref", "refs/heads/main", commit, self.newest or "0" * len(commit))
        self.newest, self.points = commit, self.points + 1
        if self.points % 100 == 0:
            self.tidy()

    def take(self):
        """The live folder's changes go into the copy, as a commit. Returns the newest one ("": there is none)."""
        self.wrong = []
        try:
            self.unlock(60)
            self.ready()
            self.exchange()
            self.save()
        except (OSError, ValueError) as e:  # (the next time does it all)
            self.fails(e)
        return self.newest

    def merge(self, ref):
        """The other side's come in."""
        self.wrong = []
        try:
            self.ready()
            if self.changed:
                raise ValueError("what is new here could not be saved yet, so it waits")
            self.join(self.git("rev-parse", "-q", "--verify", f"{ref}^{{commit}}"))
        except (OSError, ValueError) as e:
            self.fails(e, "the other side's did not come in: ")
        said = self.wrong
        self.take()
        self.wrong = said + self.wrong
        return self.newest

    def join(self, its):
        ours, theirs = self.git("rev-list", "--left-right", "--count", f"{self.newest}...{its}").split() if self.newest else "01"
        if theirs == "0":
            return
        if ours == "0":
            self.point(its)
        else:
            for how in ([], ["-X", "no-renames"]):  # (a note with a new name gets what the others wrote in it under its old one. If they have a new one of that name, it can't)
                done, sides = git(self.copy, "merge-tree", "--write-tree", "--allow-unrelated-histories", "--no-messages", *how, "-z", self.newest, its), {}
                tree, *odd = done.stdout.split("\0")
                for x in filter(None, odd):  # one side deleted what the other wrote in: it stays. Anything else can't be merged
                    about, _, name = x.partition("\t")
                    sides.setdefault(name, set()).add(about.split()[2])
                if works := re.fullmatch("[0-9a-f]{40,64}", tree) and not any({"2", "3"} <= x for x in sides.values()):
                    break
            if not works:
                raise ValueError(f"git merge-tree: {(done.stderr.strip() or ' '.join(sides))[-200:]}")
            self.move(tree, self.newest, its)
        self.read()


def folders():
    """name -> its live folder, for every project of mine that has notes here or in the copies."""
    root = os.path.expanduser("~").replace("/", "-")
    found = {os.path.basename(os.path.dirname(d)): d for d in glob.glob(f"{LIVE}/*/memory") if not os.path.islink(d)}
    found |= {n: f"{LIVE}/{n}/memory" for n in (os.listdir(f"{KEPT}/notes") if os.path.isdir(f"{KEPT}/notes") else [])}
    return {n: d for n, d in found.items() if any(n == root + x or n.startswith(root + x + "-") for x in FOLDERS)}


def notes(name):
    return Notes(f"{LIVE}/{name}/memory", f"{KEPT}/notes/{name}")


def serve():
    """`take`, `merge NAME…` and `check NAME…`, one a line; the answer is each folder's newest commit, `! …` for what did not work, then a dot."""
    os.makedirs(KEPT, exist_ok=True)
    only = open(f"{KEPT}/lock", "w")
    fcntl.flock(only, fcntl.LOCK_EX)  # (that of a connection which is gone may still be at it)
    mine = {}
    for line in sys.stdin:
        what, *names = line.split()
        for name in sorted(set(folders()) | set(names)) if what == "take" else names:
            if name not in mine:
                mine[name] = notes(name)
            print(name, mine[name].take() if what == "take" else mine[name].check() if what == "check" else mine[name].merge("from-home"))
            for x in mine[name].wrong[:20]:
                print("!", re.sub(r"[^ -~]", "?", f"{name}: {x}")[:400])
        print(".", flush=True)


if __name__ == "__main__":
    serve()
