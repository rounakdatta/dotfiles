"""python3 test_halts.py [one in]: the exchange of notes ends at each of its steps, or at one in so many of them.

Once by a kill of both sides, which then start anew from what is on their disks. Once by a full disk, which has
room again a round later. And twice only that step fails, and both go on: it did not happen, or it did and they are
told that it didn't (a git that was killed, before its work or after it). Nothing may be lost, nothing deleted may
come back, and both must end up the same.
"""
import itertools, os, shutil, subprocess, sys, tempfile

import notes

EVERY = int((sys.argv[1:] or ["1"])[0])
T = tempfile.mkdtemp()
real = {(where, what): getattr(where, what) for where, what in ((notes, "git"), (notes, "swap"), (notes, "put"), (subprocess, "run"), (shutil, "rmtree"), *((os, x) for x in ("replace", "rename", "link", "remove", "makedirs", "setxattr", "fsync")))}
WRITES = {"hash-object", "mktree", "commit-tree", "update-ref", "merge-tree", "init", "config", "gc", "fetch", "push", "merge-file"}
want, bad = {}, []


def pair():
    return [notes.Notes(f"{T}/{x}/live", f"{T}/{x}/kept") for x in ("home", "away")]


def sync(home, away):
    """What lend.py does, with a folder instead of the connection."""
    there = away.take()
    home.take()
    for side, *what in ((home, "fetch", "-q", away.copy, "+main:refs/remotes/away"), (home, "push", "-q", away.copy, "+main:refs/heads/from-home")):
        if what[0] == "fetch" and not there:
            continue
        try:
            if notes.git(side.copy, *what).returncode:
                return
        except OSError:
            return
        home.merge("refs/remotes/away") if what[0] == "fetch" else away.merge("from-home")


def halting(at, how):
    """From the step `at` on (they are counted from 0) nothing works any more, or only that one doesn't. Returns what counts them."""
    count = itertools.count()

    def around(where, what):
        def step(*args, **more):
            if (now := next(count)) < at or now > at and how in (refused, unheard):
                return real[where, what](*args, **more)
            return how(what, args, more, real[where, what])
        setattr(where, what, step)

    [around(*x) for x in real]
    return count


def killed(*_):
    os.kill(os.getpid(), 9)


def full(what, args, more, go):
    """No space for anything new. What is there can still be read, moved and removed."""
    if what == "git" and args[1] in WRITES:
        return subprocess.CompletedProcess(args, 128, "", "fatal: write error: No space left on device")
    if what in ("put", "makedirs", "link", "fsync"):
        raise OSError(28, "No space left on device")
    return go(*args, **more)


def refused(what, args, more, go):
    raise OSError(12, "Cannot allocate memory") if what in ("git", "run") else OSError(5, "Input/output error")


def unheard(what, args, more, go):
    done = go(*args, **more)
    if what == "run":
        done.returncode, done.stdout = -9, b""
    return done


def again():
    for (where, what), was in real.items():
        setattr(where, what, was)


def write(side, name, content, how="w"):
    with open(f"{side.live}/{name}", how) as f:
        f.write(content)


def changes(home, away, i):
    """Of every kind, on both sides."""
    for side, x in ((home, "here"), (away, "there")):
        write(side, "both.md", f"{x} {i}\n", "a"), want["both.md"].add(f"{x} {i}")
        write(side, f"{x}{i}.md", f"new {i}\n"), want.update({f"{x}{i}.md": {f"new {i}"}})
        if f"{x}{i - 1}.md" in want:
            write(away if side is home else home, f"{x}{i - 1}.md", f"and {i}\n", "a"), want[f"{x}{i - 1}.md"].add(f"and {i}")
        for old in (f"{x}{i - 2}.md", f"{x}{i - 3}-not.md"):
            if old in want:
                os.remove(f"{side.live}/{old}"), want.pop(old)
        write(side, f"{x}{i}-not.md", f"new {i}\n"), want.update({f"{x}{i}-not.md": {f"new {i}"}})  # (nobody writes in this one)
    with open(f"{home.live}/reworded.md") as f:
        lines = f.read().splitlines()
    lines[i % len(lines)] = f"line {i % len(lines)}, now {i}"
    write(home, "reworded.md", "\n".join(lines) + "\n"), want.update({"reworded.md": set(lines)})


def compare(what, home, away):
    for side in (home, away):
        has = {f: set((notes.text(f"{side.live}/{f}") or "").splitlines()) for f in side.names(side.live)}
        odd = {f: (sorted(has.get(f, ["(none)"]))[-4:], sorted(want.get(f, ["(none)"]))[-4:]) for f in {*has, *want} if has.get(f) != want.get(f)}
        if odd or side.wrong:
            bad.append(what), print("BAD ", what, side.live.split("/")[-2], "has, wants:", odd, side.wrong)


home, away = pair()
home.ready(), away.ready()
want["both.md"], want["reworded.md"] = {"old"}, {f"line {i}" for i in range(9)}
write(home, "both.md", "old\n"), write(home, "reworded.md", "".join(f"line {i}\n" for i in range(9)))
i = 0
for how in (killed, full, refused, unheard):
    for _ in range(3):
        sync(home, away)
    for at in itertools.count(0, EVERY):
        i += 1
        changes(home, away, i)
        if how is killed:
            home, away = pair()  # (a child has what it knows by heart, so they start from the disk)
            if not (child := os.fork()):
                halting(at, how), sync(home, away), os._exit(0)
            ended = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 0
            home, away = pair()
        else:
            count = halting(at, how)
            sync(home, away), again()
            ended = next(count) <= at
        for _ in range(3):
            sync(home, away)
        compare(f"{how.__name__} at step {at}", home, away)
        if ended:
            break
    print(f"{'ok  ' if not bad else 'BAD '} {how.__name__} at each of {at} steps" + f", one in {EVERY}" * (EVERY > 1), flush=True)
shutil.rmtree(T)
sys.exit(1 if bad else 0)
