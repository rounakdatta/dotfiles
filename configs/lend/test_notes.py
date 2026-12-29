"""python3 test_notes.py [seconds] [seed]: agents write in the same notes on two computers at once.

Nothing may be lost, nothing deleted may come back, and both must end up the same.
"""
import collections, os, random, re, shutil, subprocess, sys, tempfile, threading, time

import notes

SECONDS, SEED = (int(x) for x in (sys.argv[1:] + ["8", "1"][len(sys.argv) - 1:])[:2])
T = tempfile.mkdtemp()
home, away = notes.Notes(f"{T}/home/live", f"{T}/home/kept"), notes.Notes(f"{T}/away/live", f"{T}/away/kept")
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
shutil.rmtree(T)
print("ok")
