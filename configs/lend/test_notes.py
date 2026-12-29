"""python3 test_notes.py [seconds] [seed]: agents write in the same notes on two computers at once.

Nothing may be lost, nothing deleted may come back, and both must end up the same.
"""
import collections, os, random, re, shutil, subprocess, sys, tempfile, threading, time

import notes

SECONDS, SEED = (int(x) for x in (sys.argv[1:] + ["8", "1"][len(sys.argv) - 1:])[:2])
T = tempfile.mkdtemp()
home, away = notes.Notes(f"{T}/home/live", f"{T}/home/kept"), notes.Notes(f"{T}/away/live", f"{T}/away/kept")
home.ready(), away.ready()
word = re.compile(r"[a-z]+\d+\.")
n, lock = collections.Counter(), threading.Lock()


def git(side, *args):
    done = notes.git(side.copy, *args)
    assert not done.returncode, done.stderr


def start():
    """An old set of notes at home, none on the other computer."""
    with open(f"{home.live}/MEMORY.md", "w") as f:
        f.writelines(f"- [old {i}](old{i}.md) — hook s{i}.\n" for i in range(110))
    for i in range(110):
        with open(f"{home.live}/old{i}.md", "w") as f:
            f.write(f"note {i}\nfact o{i}.\n")
    return {f"s{i}." for i in range(110)} | {f"o{i}." for i in range(110)}


same = [None]


def sync():
    """What lend.py does, with a folder instead of the connection."""
    there, here = away.take(), home.take()
    if here == there == same[0]:
        return
    if there:
        git(home, "fetch", "-q", away.copy, "+main:refs/remotes/away")
        here = home.merge("refs/remotes/away")
    git(home, "push", "-q", away.copy, "+main:refs/heads/from-home")
    n["merges"] += 1
    same[0] = away.merge("from-home")
    n["a note came in meanwhile"] += same[0] != here


expected = start()
deleted, written, stop = {}, {}, time.time() + SECONDS


def edit(path, change):
    """As an agent does it: read the whole note, think, write the whole note."""
    with open(path) as f:
        old = f.read()
    time.sleep(.002)
    if not old:  # (caught it while another agent was writing)
        return False
    new = change(old)
    if new != old:
        with open(path, "w") as f:
            f.write(new)
        written[os.path.basename(path)] = time.time()
    return True


def agent(side, r):
    while time.time() < stop:
        time.sleep(r.uniform(.05, .35))
        with lock:
            n["changes"] += 1
            u = f"u{n['changes']}."
        kind, name = r.random(), f"n{u[:-1]}.md"
        try:
            if kind < .45:
                with open(f"{side.live}/{name}", "w") as f:
                    f.write(f"new\nfact {u}\n")
                edit(f"{side.live}/MEMORY.md", lambda s: s + f"- [n]({name}) — hook i{u}\n")
                expected.update({u, "i" + u})
            elif kind < .52:
                f = r.choice([x for x in os.listdir(side.live) if x.startswith("nu") and x not in deleted] or [""])
                if f:
                    with open(f"{side.live}/{f}") as g:
                        had = set(word.findall(g.read()))
                    os.remove(f"{side.live}/{f}")
                    deleted[f] = time.time()
                    expected.difference_update(had)
            elif kind < .8:
                f = r.choice(sorted(side.names(side.live) - {"MEMORY.md"}) or [""])
                if f:
                    if edit(f"{side.live}/{f}", lambda s: s + f"more {u}\n"):
                        expected.add(u)
            else:
                old = []

                def reword(s):
                    lines = s.split("\n")
                    i = r.randrange(len(lines) - 1)
                    if m := re.search(r"hook (\S+)$", lines[i]):
                        old.append(m[1])
                        lines[i] = lines[i].replace("hook " + m[1], "hook " + u)
                    return "\n".join(lines)

                edit(f"{side.live}/MEMORY.md", reword)
                if old:
                    expected.discard(old[0])
                    expected.add(u)
        except FileNotFoundError:
            n["note was being replaced"] += 1


def keep_syncing():
    while time.time() < stop:
        sync()
        n["syncs"] += 1
        time.sleep(.3)


threads = [threading.Thread(target=agent, args=(s, random.Random(SEED * 7 + i))) for i, s in enumerate((home, away))]
threads.append(threading.Thread(target=keep_syncing))
[t.start() for t in threads]
[t.join() for t in threads]
time.sleep(.1)
for _ in range(4):
    sync()


def everything(side):
    return {f: notes.text(f"{side.live}/{f}") for f in side.names(side.live)}


a, b = everything(home), everything(away)
lost = expected - set(word.findall("\n".join(a.values())))
back = [f for f in deleted if f in a and written.get(f, 0) < deleted[f] - 8]
print(f"seed {SEED}: {dict(n)}, saved from an old copy {home.saved + away.saved}, lost {len(lost)} of {len(expected)}, "
      f"deleted {len(deleted)}, came back {len(back)}")
assert a == b, "the two sides differ"
assert not lost, sorted(lost)[:9]
assert not back, back
assert not any("<<<<" in x or ">>>>" in x for x in a.values()), "conflict marks"

# A note that is really a link to a file on this computer, or a folder, brings nothing out of it.
with open(f"{T}/private", "w") as f:
    f.write("PRIVATE\n")
os.symlink(f"{T}/private", f"{away.copy}/link.md")
os.symlink(f"{T}/private", f"{away.live}/live-link.md")
os.makedirs(f"{away.copy}/folder.md")
with open(f"{away.copy}/folder.md/x.md", "w") as f:
    f.write("x\n")
bare = {k: v for k, v in notes.ENV.items() if not k.startswith("GIT_CONFIG_")}
for do in (["add", "-A"], ["commit", "-qm", "links"]):
    subprocess.run(["git", "-C", away.copy, *do], env=bare, check=True)
assert "120000" in subprocess.run(["git", "-C", away.copy, "ls-tree", "HEAD", "link.md"], capture_output=True, text=True).stdout
git(home, "fetch", "-q", away.copy, "+main:refs/remotes/away")
home.merge("refs/remotes/away")
sync(), sync()
assert os.path.exists(f"{home.copy}/link.md") and not any("PRIVATE" in (x or "") for s in (home, away) for x in everything(s).values())
[os.remove(f"{s.live}/link.md") for s in (home, away) if os.path.exists(f"{s.live}/link.md")]
os.remove(f"{away.live}/live-link.md")
sync(), sync()

# After a restart it still knows what was deleted here and what was added there.
os.remove(f"{home.live}/old5.md")
with open(f"{away.live}/while-away.md", "w") as f:
    f.write("written while home was down\n")
home, away = notes.Notes(home.live, f"{T}/home/kept"), notes.Notes(away.live, f"{T}/away/kept")
sync(), sync()
assert not os.path.exists(f"{away.live}/old5.md") and os.path.exists(f"{home.live}/while-away.md")

# A new, empty computer gets everything and deletes nothing.
shutil.rmtree(f"{T}/away")
away = notes.Notes(f"{T}/away/live", f"{T}/away/kept")
sync(), sync()
assert everything(away) == everything(home) and len(everything(home)) > 100
assert not home.wrong + away.wrong, home.wrong + away.wrong


# -- what must not stop the rest, nor lose anything ---------------------------------------------------

def write(side, name, content, how="w"):
    with open(f"{side.live}/{name}", how, **({} if "b" in how else notes.BYTES)) as f:
        f.write(content)


def read(side, name):
    return notes.text(f"{side.live}/{name}")


def check(what, right, *saw):
    print("ok  " if right else "BAD ", what)
    assert right, saw


def settled():
    """Both have all of it. (A note that was just written waits for a moment.)"""
    for _ in range(4):
        time.sleep(.02), sync()


# A project is deleted with its notes, on either side: they come back, and nothing goes on the other one.
for side, other in ((home, away), (away, home)):
    before = everything(other)
    shutil.rmtree(side.live)
    settled()
    check("a folder that was deleted comes back", everything(side) == everything(other) == before and not side.wrong, side.wrong)
    side_again = notes.Notes(side.live, side.kept)
    shutil.rmtree(side.live)
    side_again.take()
    check("and so after a restart", everything(side_again) == before)

# The same note goes on both sides within one round, at either moment.
write(home, "twice.md", "x\n"), write(home, "twice2.md", "x\n"), settled()
os.remove(f"{away.live}/twice.md"), away.take(), os.remove(f"{home.live}/twice.md")
settled()
write(home, "third.md", "y\n")
away.take(), os.remove(f"{away.live}/twice2.md"), os.remove(f"{home.live}/twice2.md")
settled()
check("deleted on both sides at once", not home.wrong + away.wrong and "twice.md" not in {**home.seen, **away.seen} and read(away, "third.md") == "y\n"
      and read(away, "twice2.md") is None, home.wrong, away.wrong)

# A zero byte: both sides' lines stay.
write(home, "zero.md", "one\0\ntwo\n"), settled()
write(away, "zero.md", "there\n", "a"), away.take()
write(home, "zero.md", "here\n", "a")
settled()
check("lines beside a zero byte", {"one", "two", "there", "here"} <= set((read(home, "zero.md") or "").replace("\0", "").split()) and read(away, "zero.md") == read(home, "zero.md"), read(home, "zero.md"))
check("a merge that fails keeps both", set(notes.union("a\n", "a\nb\0\n", "a\nc\n").replace("\0", "").split()) == {"a", "b", "c"})

# Somebody writes in a note at the very moment when a merged one takes its place.
def just_then(what, name, act):
    """`act` happens right before `what`, which puts the note there."""
    module, real = (notes, notes.swap) if what == "swap" else (os, getattr(os, what))

    def later(a, b):
        if name in (os.path.basename(a), os.path.basename(b)) and home.live in b:
            setattr(module, what, real)
            act()
        return real(a, b)

    setattr(module, what, later)


def replaced(name, content):
    write(home, f".{name}.tmp", content), os.replace(f"{home.live}/.{name}.tmp", f"{home.live}/{name}")


def there_too(name):
    write(away, name, "from there\n", "a"), settled()
    return read(home, name) == read(away, name) and set(read(home, name).splitlines())


for name, what, act in (("in-place.md", "written", lambda: write(home, "in-place.md", "old\nfrom here\n")), ("anew.md", "replaced", lambda: replaced("anew.md", "old\nfrom here\n"))):
    write(home, name, "old\n"), settled(), just_then("swap", name, act)
    check(f"a note that is {what} just then keeps both", there_too(name) == {"old", "from here", "from there"}, read(home, name), read(away, name))
write(home, "open.md", "old\n"), settled()
with open(f"{home.live}/open.md", "a") as f:
    first = there_too("open.md")
    f.write("from here\n")
settled()
check("and so does one that somebody had open", first == {"old", "from there"} and set(read(away, "open.md").splitlines()) == {"old", "from here", "from there"} and read(home, "open.md") == read(away, "open.md"), read(home, "open.md"))
write(home, "older.md", "old\n"), settled(), there_too("older.md"), just_then("swap", "older.md", lambda: write(home, "older.md", "old\nfrom here\n"))
write(away, "older.md", "more\n", "a"), settled()
check("even by somebody who had an older one in hand", set(read(home, "older.md").splitlines()) == {"old", "from here", "from there", "more"} and read(home, "older.md") == read(away, "older.md"), read(home, "older.md"))
write(home, "goes.md", "old\n"), settled(), just_then("swap", "goes.md", lambda: os.remove(f"{home.live}/goes.md"))
check("one that is deleted just then stays, since the others wrote in it", there_too("goes.md") == {"old", "from there"}, read(home, "goes.md"))
write(home, "gone.md", "old\n"), settled(), os.remove(f"{away.live}/gone.md")
just_then("rename", "gone.md", lambda: write(home, "gone.md", "from here\n", "a"))
settled()
check("one that is deleted there while somebody writes here stays, too", read(home, "gone.md") == read(away, "gone.md") == "old\nfrom here\n", read(home, "gone.md"), read(away, "gone.md"))
write(away, "new.md", "from there\n"), just_then("link", "new.md", lambda: write(home, "new.md", "from here\n"))
settled()
check("a new one of the same name on both sides", set(read(home, "new.md").splitlines()) == {"from here", "from there"} and read(home, "new.md") == read(away, "new.md"), read(home, "new.md"))
write(home, "full.md", "old\n"), settled()
with open(f"{home.live}/full.md", "a") as f:
    there_too("full.md"), f.write("from here\n")
real, notes.put = notes.put, lambda *_: (_ for _ in ()).throw(OSError(28, "No space left on device"))
time.sleep(.02), home.take()
notes.put, said = real, home.wrong
settled()
check("if that can't be kept at once, then later", any("No space" in x for x in said) and set(read(away, "full.md").splitlines()) == {"old", "from here", "from there"} and not home.wrong, said, read(away, "full.md"))
write(home, "grows.md", "old\n"), settled()
with open(f"{home.live}/grows.md", "a") as f:
    there_too("grows.md"), f.write("x" * notes.LARGEST)
home.take()
said = home.wrong
write(home, "grows.md", "goes on\n", "a"), settled()
check("one that grew too large meanwhile is said once", [x.split(":")[0] for x in said] == ["grows.md"] and not home.wrong and set(read(away, "grows.md").splitlines()) == {"old", "from there", "goes on"}, said, home.wrong, read(away, "grows.md"))


def later(seconds):
    """So long nobody looked."""
    for s in (home, away):
        for x in [x for files in s.taken.values() for x in files]:
            x[2] -= seconds
        s.gave = {f: [(before, after, when - seconds) for before, after, when in gave] for f, gave in s.gave.items()}
    settled()


later(11)
check("ten seconds later nobody looks any more", not any(s.taken for s in (home, away)), home.taken, away.taken)
many, notes.OPEN = [f"many{i}.md" for i in range(5)], 3
for name in many:
    write(home, name, "old\n")
settled()
for name in many:
    write(away, name, "from there\n", "a")
settled()
first = [read(home, name) for name in many]
later(11)
check("no more than so many at once, the others a moment later", first == ["old\nfrom there\n"] * 3 + ["old\n"] * 2 and all(read(s, name) == "old\nfrom there\n" for s in (home, away) for name in many), first)
notes.OPEN = 200

# An agent had read a note before we wrote in it, and writes the old one back, with a line of its own. We look again only a while later.
for seconds in (15, 100):
    name = f"stale{seconds}.md"
    write(home, name, "old\n"), settled(), there_too(name)
    write(home, name, "old\nfrom here\n"), later(seconds)
    check(f"an old one that is written back, {seconds} seconds before we look", read(away, name) == read(home, name) and set(read(home, name).splitlines()) == {"old", "from here", "from there"}, read(home, name))
later(61), write(home, name, "old\nfrom here\n"), settled()
check("a minute later, what came from there can be deleted here", read(away, name) == read(home, name) == "old\nfrom here\n", read(home, name), read(away, name))

# What is no UTF-8 comes over as it is.
write(home, "latin.md", b"caf\xe9\n", "wb"), os.utime(f"{home.live}/latin.md", (1, 1)), settled()
with open(f"{away.live}/latin.md", "rb") as f:
    check("not UTF-8", f.read() == b"caf\xe9\n" and not home.wrong + away.wrong, home.wrong, away.wrong)

# One that can't be read is left out and named, and what comes after it goes on.
for name in ("odd-link", "odd-folder", "odd-pipe", "odd-large", "odd-locked"):
    write(home, f"{name}.md", "fine so far\n")
settled()
for name in ("odd-link", "odd-folder", "odd-pipe", "odd-large"):
    os.remove(f"{home.live}/{name}.md")
os.symlink(f"{T}/private", f"{home.live}/odd-link.md"), os.mkdir(f"{home.live}/odd-folder.md"), os.mkfifo(f"{home.live}/odd-pipe.md")
write(home, "odd-large.md", "x" * (notes.LARGEST + 1))
write(home, "odd-locked.md", "changed\n"), os.chmod(f"{home.live}/odd-locked.md", 0)
write(home, "z-after.md", "it goes on\n")
settled()
check("the notes after an odd one", read(away, "z-after.md") == "it goes on\n")
check("and each odd one is named", all(any(x.startswith(f"odd-{k}.md: ") for x in home.wrong) for k in ("link", "folder", "pipe", "large", *(["locked"] if os.getuid() else []))), home.wrong)
check("and stays as it was there", all(read(away, f"odd-{k}.md") == "fine so far\n" for k in ("link", "folder", "pipe", "large", "locked")))
os.rmdir(f"{home.live}/odd-folder.md"), [os.remove(f"{home.live}/odd-{k}.md") for k in ("link", "pipe", "large", "locked")]
settled()
check("until it is in order again", not home.wrong and not any(x.startswith("odd-") for x in everything(away)), home.wrong, everything(away).keys())

# A git that was killed leaves its lock: it is said, nothing is lost, and it heals.
for side, lock in ((home, "index.lock"), (away, "index.lock"), (home, "refs/heads/main.lock"), (away, "HEAD.lock")):
    path, name = f"{side.copy}/.git/{lock}", f"locked{n['locks']}.md"
    n["locks"] += 1
    open(path, "w").close()
    write(side, name, "written meanwhile\n")
    time.sleep(.02), side.take()
    check(f"a leftover {lock} is said", side.wrong, side.wrong)
    os.utime(path, (time.time() - 90,) * 2)
    settled()
    check("and gone a minute later", not side.wrong and read(home, name) == read(away, name) == "written meanwhile\n", side.wrong)

# A merge that was left in the middle.
write(home, "middle.md", "a\n"), settled()
write(home, "middle.md", "home\n", "a"), write(away, "middle.md", "away\n", "a"), time.sleep(.02), home.take(), away.take()
git(home, "fetch", "-q", away.copy, "+main:refs/remotes/away")
notes.git(home.copy, "merge", "--no-commit", "--no-ff", "refs/remotes/away")
assert os.path.exists(f"{home.copy}/.git/MERGE_HEAD")
home = notes.Notes(home.live, home.kept)
settled()
check("a merge that was left in the middle", not home.wrong and set(read(home, "middle.md").split()) == {"a", "home", "away"} and everything(home) == everything(away), home.wrong)

# What can't be merged is said, and tried again.
home.merge("refs/remotes/nowhere")
check("a merge that can't be", any(x.startswith("git merge:") for x in home.wrong), home.wrong)

# The other side's helper says what is wrong, and one at a time.
env = os.environ | {"HOME": f"{T}/there", "LEND_KEPT": f"{T}/there/kept"}
name = f"{T}/there".replace("/", "-") + "-work"
folder = f"{T}/there/.claude/projects/{name}/memory"
os.makedirs(folder), os.makedirs(f"{folder}/odd\nname.md"), os.makedirs(f"{T}/there/kept/notes/{name}/seen")
with open(f"{T}/there/kept/notes/{name}/seen/odd\nname.md", "w") as f:
    f.write("was a note\n")
with open(f"{folder}/fine.md", "w") as f:
    f.write("fine\n")
os.utime(f"{folder}/fine.md", (1, 1))
helper = lambda: subprocess.Popen([sys.executable, "-B", "notes.py"], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
first = helper()
print("take", file=first.stdin, flush=True)
said = [first.stdout.readline() for _ in range(3)]
check("the helper names what is wrong in one line", re.fullmatch(rf"{re.escape(name)} [0-9a-f]{{40}}\n", said[0]) and said[1].startswith(f"! {name}: odd?name.md: ") and said[2] == ".\n", said)
second = helper()
print("take", file=second.stdin, flush=True)
time.sleep(.5)
import select
check("a second one waits", not select.select([second.stdout], [], [], 0)[0])
first.stdin.close()
check("until the first is gone", second.stdout.readline().startswith(name))
second.stdin.close(), first.wait(9), second.wait(9)
shutil.rmtree(T)
print("ok")
