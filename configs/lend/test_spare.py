"""python3 test_spare.py: work on another computer, which is then gone. What only it had must come back from here."""
import contextlib, glob, importlib.util, io, json, os, re, shutil, signal, subprocess, sys, tempfile, time, types, urllib.parse

T = tempfile.mkdtemp()
THERE, HOME, HUB = f"{T}/there/home/rounak", f"{T}/home", f"{T}/hub"
os.environ |= {"HOME": HOME, "GIT_CONFIG_GLOBAL": f"{T}/gitconfig", "GIT_SSH_COMMAND": f"{T}/ssh", "GIT_SSH_VARIANT": "ssh"}
with open(f"{T}/ssh", "w") as f:  # (`hub:app.git` is on another machine, as far as git and lend know)
    f.write(f"#!/bin/sh\nwhile [ $# -gt 2 ]; do shift; done\n[ $1 = hub ] && cd {HUB} && exec sh -c \"$2\"\n")
os.chmod(f"{T}/ssh", 0o755)
with open(f"{T}/gitconfig", "w") as f:
    f.write("[user]\nname = me\nemail = me@example.com\n[init]\ndefaultBranch = main\n[protocol \"file\"]\nallow = always\n")
[os.makedirs(x) for x in (THERE, HOME, HUB)]
sys.dont_write_bytecode = True
import spare

bad, asked, slow = [], [], []


def check(what, right, *seen):
    print("ok  " if right else "BAD ", what)
    if not right:
        bad.append(what)
        print("      saw:", *seen, sep="\n        ")


def sh(line, home=THERE):
    done = subprocess.run(line, shell=True, cwd=home, env=os.environ | {"HOME": home}, capture_output=True, text=True)
    assert not done.returncode, (line, done.stderr)
    return done.stdout.strip()


def write(path, content, home=THERE):
    path = f"{home}/{path}"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(content)


def receive(command, f, most, timeout=60):
    """What lend.py does over the connection."""
    asked.append(command)
    if any(x in command for x in slow):
        raise ValueError("not done after 300 s")
    command = command.replace("nice -n 19 lend-spare", f"{sys.executable} -B {os.path.abspath('spare.py')}")
    done = subprocess.run(command, shell=True, cwd=THERE, env=os.environ | {"HOME": THERE}, capture_output=True, text=False)
    if done.returncode:
        raise ValueError(done.stderr.decode())
    f.write(done.stdout[:most])
    return len(done.stdout[:most])


def looks(folder):
    """Everything about a checkout that somebody who works in it would miss."""
    return sh("git status --porcelain=v1 -b --untracked-files=all; git diff HEAD 2>/dev/null; git symbolic-ref -q HEAD; git rev-parse -q --verify HEAD; "
              "git for-each-ref --format='%(refname) %(objectname)' refs/heads; git stash list --format='%H %gs'; ls -A; true", folder)


# -- there: every kind of work that no remote has ---------------------------------------------------
sh(f"git init -q --bare {HUB}/app.git && git init -q --bare {HUB}/clean.git && mkdir work")
sh(f"git clone -q hub:app.git app 2>/dev/null; cd app && echo one > a && echo '*.log' > .gitignore && git add . && git commit -qm one && git push -q origin main", f"{THERE}/work")
app = f"{THERE}/work/app"
sh("git checkout -qb feature && echo two > b && git add . && git commit -qm two", app)  # a commit that was never pushed
sh("echo stashed >> a && git stash push -qm 'a name of its own' && echo again >> b && git stash -q", app)
sh("echo changed >> a && rm b && echo staged > c && git add c && echo new > 'n e w' && ln -s a link && echo noise > x.log && mkdir -p deep/er && echo d > deep/er/d", app)
sh(f"git worktree add -q -b other {THERE}/elsewhere/tree main && echo w >> {THERE}/elsewhere/tree/a", app)
sh("git worktree add -q --detach ../loose-head main && cd ../loose-head && echo h > h && git add h && git commit -qm 'on no branch'", app)
sh(f"git clone -q hub:app.git group/clean && git clone -q hub:app.git group/behind && cd group/clean && echo p > p && git add p && git commit -qm pushed && git push -q", f"{THERE}/work")
sh("git init -q lonely && cd lonely && echo l > l && git add . && git commit -qm alone && cd .. && git init -q unborn && echo u > unborn/u", f"{THERE}/work")
sh("git init -q app/inner && echo i > app/inner/i", f"{THERE}/work")
# (what only a tag has, and a tag that was never pushed on what was)
sh("git checkout -q main && echo before > rebase && git add rebase && git commit -qm before && git tag before-rebase && git reset -q --hard HEAD~1 && git tag -a mine -m mine", f"{THERE}/work/group/behind")
# (a branch that was merged and is gone from the remote, with a commit on it that was never pushed; and one without)
sh(f"git clone -q hub:app.git merged && cd merged && git checkout -qb gone && echo 1 > 1 && git add . && git commit -qm 1 && git push -qu origin gone && echo 2 > 2 && git add . && git commit -qm 2 "
   "&& git checkout -qb gone-too main && echo 3 > 3 && git add . && git commit -qm 3 && git push -qu origin gone-too && git push -q origin --delete gone && git fetch -q", f"{THERE}/work")
# (a second remote that is dead, with a password in its address, and others without any)
sh("git remote add fork https://me:SECRET@127.0.0.1:1/fork.git && git remote add ssh ssh://git@127.0.0.1:1/x.git && git config remote.nowhere.prune true && git config remote.empty.url ''", f"{THERE}/work/merged")
# (old history that a strict git refuses)
sh(f"""git init -q --bare {HUB}/old.git && git clone -q hub:old.git old 2>/dev/null; cd old && echo o > o && git add o && tree=$(git write-tree) &&
   c=$(printf 'tree %s\\nauthor a <a@example.com> 1 +051800\\ncommitter a <a@example.com> 1 +051800\\n\\nold\\n' $tree | git hash-object -t commit -w --literally --stdin) &&
   git reset -q --hard $c && git push -q origin main && echo n > n && git add n && git commit -qm new""", f"{THERE}/work")
sh("cp -r old old-alone && cd old-alone && git remote remove origin", f"{THERE}/work")
# (clones that leave files out until they are needed: a branch that is gone from the remote, one with a commit of mine on it, and a sparse one in the middle of a merge)
sh(f"""git init -q --bare {HUB}/part.git && git -C {HUB}/part.git config uploadpack.allowFilter true && git clone -q hub:part.git {T}/other 2>/dev/null; cd {T}/other &&
   mkdir in out && echo 1 > in/a && echo 1 > out/b && git add . && git commit -qm 1 && git push -q origin main && git checkout -qb theirs && for i in 2 3 4; do echo $i > out/b; git commit -qam $i; done && git push -q origin theirs &&
   git checkout -q main && echo main > in/a && echo main > out/b && echo main > out/new && git add . && git commit -qm main""", THERE)
sh(f"""git clone -q --filter=blob:none hub:part.git part && cd part && git checkout -q theirs && git checkout -qb on-theirs && echo mine > mine && git add mine && git commit -qm mine && git checkout -q main &&
   git -C {T}/other push -q origin main :theirs && git worktree add -q --no-checkout ../sparse -b sparse && cd ../sparse && git sparse-checkout set in && git checkout -q sparse && echo sparse > in/a && git commit -qam sparse &&
   git fetch -q --prune && ! git merge -q origin/main 2>/dev/null >&2""", f"{THERE}/work")
# (two files renamed to one name, unresolved)
sh("""git init -q renames && cd renames && seq 9 > x && seq 20 30 > y && git add . && git commit -qm 1 && git checkout -qb b && git mv x z && git commit -qam b && git checkout -q main && git mv x w && git commit -qam a && ! git merge -q b >/dev/null 2>&1""", f"{THERE}/work")
sh(f"mkdir -p {THERE}/.cache/claude-ptc && git clone -q hub:app.git {THERE}/.cache/claude-ptc/own && echo own > {THERE}/.cache/claude-ptc/own/work.py && git clone -q hub:app.git .hidden && echo hidden > .hidden/work.py", f"{THERE}/work")
sh("mkdir names && cd names && git init -q a--b && echo 1 > a--b/1 && mkdir a && git init -q a/b && echo 2 > a/b/2", f"{THERE}/work")
sh(f"git init -q --bare bare.git && git -C old push -q ../bare.git main", f"{THERE}/work")
sh(f"git -C group/clean worktree add -q --detach {T}/far-away && echo far > {T}/far-away/far", f"{THERE}/work")
write("work/notes.txt", "loose")
write("work/plans/a/b.md", "loose too")
write("work/plans/node_modules/x.js", "no")
write(".cache/claude-ptc/run.sh", "echo hi")
os.chmod(f"{THERE}/.cache/claude-ptc/run.sh", 0o755)
with open(f"{THERE}/work/plans/huge", "wb") as f:
    f.truncate(spare.BIG + 1)
os.symlink("/etc/passwd", f"{THERE}/work/plans/to-elsewhere")
W, P = ".claude/projects/-home-rounak-work", ".claude/projects/-home-rounak-personal"
write(f"{W}/s1.jsonl", '{"n": 1}\n' * 2000)
write(f"{W}-byoc/s2/subagents/agent-1.jsonl", '{"sub": 1}\n')
write(f"{W}/s1/tool-results/big.txt", "no")
write(f"{P}/private.jsonl", "no")
write(".codex/sessions/2026/12/29/r.jsonl", '{"codex": 1}\n')
write(f"{W}/both.jsonl", "same start\nthere\n")
write(f"{W}/both.jsonl", "same start\nhere\n", HOME)
write(f"{W}/moved.jsonl", "x" * 9000 + "\nand on\n")
write(f"{W}/moved.jsonl", "x" * 9000 + "\n", HOME)
before = {x: looks(f"{THERE}/{x}") for x in ("work/app", "elsewhere/tree", "work/loose-head", "work/group/clean", "work/group/behind", "work/lonely", "work/unborn", "work/app/inner", "work/merged",
                                             "work/old", "work/old-alone", "work/part", "work/sparse", "work/renames", "work/names/a--b", "work/names/a/b", ".cache/claude-ptc/own", "work/.hidden")}
objects = sh("find . -path '*/.git/*' -type f | sort | xargs sha1sum")

# -- it comes home ----------------------------------------------------------------------------------
kept = spare.Spare(receive)
came = kept.fetch()
check("nothing went wrong", not kept.trouble, *kept.trouble)
check("the repositories there noticed nothing", sh("find . -path '*/.git/*' -type f | sort | xargs sha1sum") == objects)
home = lambda path: open(f"{HOME}/{path}").read() if os.path.isfile(f"{HOME}/{path}") else None
K = ".local/share/lend/from-there"
check("chats, where they would be here", home(f"{W}/s1.jsonl") == '{"n": 1}\n' * 2000 and home(f"{W}-byoc/s2/subagents/agent-1.jsonl") and home(".codex/sessions/2026/12/29/r.jsonl"))
check("no personal ones", not os.path.exists(f"{HOME}/{P}") and not os.path.exists(f"{HOME}/{K}/{P}"))
check("one that went on there goes on here", home(f"{W}/moved.jsonl") == "x" * 9000 + "\nand on\n")
check("one that went on in both places: both", home(f"{W}/both.jsonl") == "same start\nhere\n" and home(f"{K}/{W}/both.jsonl") == "same start\nthere\n")
check("loose files", home(f"{K}/work/notes.txt") == "loose" and home(f"{K}/work/plans/a/b.md") and home(f"{K}/.cache/claude-ptc/run.sh"))
check("no huge ones, no links, nothing that is made again", sorted(os.listdir(f"{HOME}/{K}/work/plans")) == ["a"], os.listdir(f"{HOME}/{K}/work/plans"))
made = lambda kind: {urllib.parse.unquote(x.removesuffix(kind)) for x in os.listdir(f"{HOME}/{K}/{spare.MADE}") if x.endswith(kind)}
check("a list of every repository", made(".json") == {"work/app", "work/app/inner", "work/group/clean", "work/group/behind", "work/lonely", "work/unborn", "work/merged", "work/old", "work/old-alone",
                                                     "work/part", "work/renames", "work/names/a--b", "work/names/a/b", "work/bare.git", ".cache/claude-ptc/own", "work/.hidden"}, made(".json"))
check("a worktree outside of its home", f"{T}/far-away" in open(f"{HOME}/{K}/{spare.MADE}/work%2Fgroup%2Fclean.json").read())
sh(f"git worktree remove --force {T}/far-away", f"{THERE}/work/group/clean")
kept.fetch()
check("no bundle where the remote has it all", not os.path.exists(f"{THERE}/{spare.MADE}/work%2Fgroup%2Fclean.bundle") and '"bundle": false' in open(f"{HOME}/{K}/{spare.MADE}/work%2Fgroup%2Fclean.json").read())
listed = open(f"{HOME}/{K}/{spare.MADE}/work%2Fmerged.json").read()
check("no password in a remote's address, but its user where that isn't one", "SECRET" not in listed and "https://127.0.0.1:1/fork.git" in listed and "ssh://git@127.0.0.1:1/x.git" in listed, listed)
check("a file that can be run", os.access(f"{HOME}/{K}/.cache/claude-ptc/run.sh", os.X_OK) and not os.access(f"{HOME}/{K}/work/notes.txt", os.X_OK))

clock, second = time.time, time.time()
time.time = lambda: second  # (all of it within one second, as on a fast computer)
sh("mv notes.txt n && mkdir notes.txt && mv n notes.txt/inside && rm -r plans/a && echo file > plans/a", f"{THERE}/work")
kept.fetch()
check("a folder where a file was, and the reverse", home(f"{K}/work/notes.txt/inside") == "loose" and home(f"{K}/work/plans/a") == "file\n" and not kept.trouble, *kept.trouble)
sh("mv notes.txt/inside n && rmdir notes.txt && mv n notes.txt && rm plans/a && mkdir plans/a && echo loose too > plans/a/b.md", f"{THERE}/work")
os.remove(f"{HOME}/{K}/.cache/claude-ptc/run.sh")
kept.fetch()
check("back again, with what was lost here", home(f"{K}/work/notes.txt") == "loose" and home(f"{K}/work/plans/a/b.md") and home(f"{K}/.cache/claude-ptc/run.sh") and not kept.trouble, *kept.trouble)
check("each time what was here is only put aside", [home(x) for x in sorted(glob.glob(f"{K}/work/notes.txt.was-*", root_dir=HOME))] == ["loose", None]
      and [home(f"{x}/inside") for x in sorted(glob.glob(f"{K}/work/notes.txt.was-*", root_dir=HOME))] == [None, "loose"], os.listdir(f"{HOME}/{K}/work"))
time.time = clock

for i, content in enumerate(("one", "two")):
    write("work/plans/twice", content), os.utime(f"{THERE}/work/plans/twice", ns=(10**18 + i * 10**7,) * 2)
    kept.fetch()
check("one that changes twice within a second", home(f"{K}/work/plans/twice") == "two", home(f"{K}/work/plans/twice"))


def meanwhile(command, *rest, **more):
    """A file is deleted there between the list and its turn."""
    if "notes.txt" in command:
        os.remove(f"{THERE}/work/notes.txt")
    return receive(command, *rest, **more)


write("work/notes.txt", "loose, and longer")
write("work/plans/z", "after it")
kept.receive = meanwhile
kept.fetch()
check("one that goes at that moment: the rest comes, and what was here stays", home(f"{K}/work/plans/z") and home(f"{K}/work/notes.txt") == "loose" and not kept.trouble, *kept.trouble)
kept.receive = receive
write("work/notes.txt", "loose")
kept.fetch()

asked.clear()
check("again: only the question, nothing comes", kept.fetch() == 0 and len(asked) == 1 and not kept.trouble, *asked)
[write(f"work/many/{i}'s file", f"{i}" * i) for i in range(1500)], asked.clear()
many = kept.fetch()
check("many small files come in lots", many == 1500 and len(asked) < 6 and not kept.trouble and all(home(f"{K}/work/many/{i}'s file") == f"{i}" * i for i in range(1500)), many, len(asked), *kept.trouble)
check("with the time they had", os.stat(f"{HOME}/{K}/work/many/7's file").st_mtime_ns == os.stat(f"{THERE}/work/many/7's file").st_mtime_ns)
shutil.rmtree(f"{THERE}/work/many"), shutil.rmtree(f"{HOME}/{K}/work/many"), kept.fetch()
with open(f"{THERE}/{W}/s1.jsonl", "a") as f:
    f.write('{"n": 2}\n')
check("a chat that grew: only its end", kept.fetch() == 1 and home(f"{W}/s1.jsonl").endswith('{"n": 1}\n{"n": 2}\n') and len(home(f"{W}/s1.jsonl")) == 2001 * 9 and kept.came < 5000, kept.came)
with open(f"{HOME}/{W}/s1.jsonl", "a") as f:
    f.write("it goes on here\n")
os.utime(f"{THERE}/{W}/s1.jsonl", (1, 1))
kept.fetch()
check("one that goes on here alone stays so", home(f"{W}/s1.jsonl").endswith("here\n") and not os.path.exists(f"{HOME}/{K}/{W}/s1.jsonl"))
sh("git push -q origin feature other", app)
sh("git fetch -q", f"{THERE}/work/group/clean")
check("what was pushed isn't fetched again", kept.fetch() <= 4 and kept.came < 9000, kept.came)
listed = lambda: {x: os.stat(f"{HOME}/{K}/{spare.MADE}/{x}").st_mtime_ns for x in os.listdir(f"{HOME}/{K}/{spare.MADE}")}

# One that fails for a while: it is said, the others go on, and what is here of it stays.
had = listed()
os.rename(f"{THERE}/work/lonely/.git/objects", f"{T}/objects")
write("work/plans/meanwhile", "x")
kept.fetch()
check("a repository that fails for an hour", "lonely" in " ".join(kept.trouble) and listed() == had and home(f"{K}/work/plans/meanwhile") == "x", *kept.trouble)
os.rename(f"{T}/objects", f"{THERE}/work/lonely/.git/objects")
kept.fetch()
check("and is in order again", not kept.trouble and listed() == had, *kept.trouble)
if os.getuid():
    write("work/lonely/closed", "x"), write("work/lonely/open", "x"), os.chmod(f"{THERE}/work/lonely/closed", 0)
    kept.fetch()
    check("a file in it that can't be read: said, and all the rest is here", "closed" in " ".join(kept.trouble) and listed() != had, *kept.trouble)
    [os.remove(f"{THERE}/work/lonely/{x}") for x in ("closed", "open")]
    kept.fetch()
    check("and in order again", not kept.trouble, *kept.trouble)

# One that takes too long is only its own fault, and a list never comes without its bundle.
slow.append("lonely.bundle")
write("work/lonely/late", "late"), write("work/plans/zz-after", "x")
had = listed()
kept.fetch()
check("one that is too slow: the rest comes", "not done after" in " ".join(kept.trouble) and home(f"{K}/work/plans/zz-after") == "x" and listed() == had, *kept.trouble)
slow.clear()
kept.fetch()
check("and it comes next time", not kept.trouble and listed() != had, *kept.trouble)
os.remove(f"{THERE}/work/lonely/late")
kept.fetch()

# A repository that somebody deletes there stays here for its 30 days.
sh("rm -rf names/a--b", f"{THERE}/work")
kept.fetch()
check("a repository that was deleted there is still here", "work/names/a--b" in made(".json") & made(".bundle") and not kept.trouble, *kept.trouble)
this = home(f"{K}/machine")

# -- what a review found ------------------------------------------------------------------------------
def about(path):
    """What is kept of the checkout there: (its list's entry, {file: what is in it})."""
    for f in glob.glob(f"{HOME}/{K}/{spare.MADE}/*.json"):
        for c in json.load(open(f))["checkouts"]:
            if c["path"] == path:
                sh(f"rm -rf {T}/look && git init -q --bare {T}/look && git -C {T}/look fetch -q hub:app.git '+refs/*:refs/hub/*' && [ ! -e '{f[:-5]}.bundle' ] || git -C {T}/look fetch -q '{f[:-5]}.bundle' '+refs/*:refs/its/*'", T)
                return c, {x: sh(f"git show {c['now']}:'{x}'", f"{T}/look") for x in sh(f"git ls-tree -r --name-only {c['now']}", f"{T}/look").splitlines()}
    return None, {}


def in_here(act=lambda *_: None, dies=()):
    """`lend-spare` runs in this process, and `act(folder, args)` before each git that it starts. One with all the words of `dies` is killed."""
    real, was, usual = spare.git, spare.HOME, spare.subprocess

    def start(args, **more):
        return subprocess.CompletedProcess(args, -9, b"", b"") if dies and {*dies} <= {*args} else subprocess.run(args, **more)

    def git_(folder, *args, **more):
        act(folder, args)
        return real(folder, *args, **more)

    def receive_(command, f, most, timeout=60):
        if "lend-spare" not in command:
            return receive(command, f, most, timeout)
        spare.git, spare.HOME, spare.subprocess = git_, THERE, types.SimpleNamespace(run=start)
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                spare.there()
        finally:
            spare.git, spare.HOME, spare.subprocess = real, was, usual
        return f.write(out.getvalue().encode())

    kept.receive = receive_
    kept.fetch()
    kept.receive = receive


sh("git clone -q hub:app.git busy && cd busy && mkdir folder && echo x > folder/x && echo y > folder/y && git add . && git commit -qm folder && git worktree add -q ../busy-2 -b busy-2", f"{THERE}/work")
write("work/busy/work.py", "hours of it"), write("work/busy-2/more.py", "more hours"), kept.fetch()
check("a checkout with work in it", about("work/busy")[1].get("work.py") == "hours of it" and not kept.trouble, *kept.trouble)
vanish = [f"{THERE}/work/busy/short-{i}" for i in range(9)]


def goes(folder, args):
    if "update-index" in args and folder.endswith("/busy"):
        [os.remove(x) for x in vanish if os.path.exists(x)]


[write(os.path.relpath(x, THERE), "x") for x in vanish]
write("work/busy/work.py", "hours of it, and more")
in_here(goes)
check("files that go between the look and their turn: all the rest is here", about("work/busy")[1].get("work.py") == "hours of it, and more" and not kept.trouble and not [x for x in about("work/busy")[1] if "short" in x], *kept.trouble)
sh("mv folder elsewhere && ln -s elsewhere folder && echo changed > a", f"{THERE}/work/busy")
kept.fetch()
check("a folder that is a link by now", about("work/busy")[1].keys() >= {"a", "work.py", "folder", "elsewhere/x", "elsewhere/y"} and about("work/busy")[1]["a"] == "changed" and "folder/x" not in about("work/busy")[1] and not kept.trouble, about("work/busy"), *kept.trouble)


def breaks(folder, args):
    if "write-tree" in args and folder.endswith("/busy"):
        raise ValueError("git write-tree in busy: it can't")


write("work/busy/work.py", "newer"), write("work/busy-2/more.py", "newer, too")
in_here(breaks)
check("one that can't be looked at: what was kept of it stays, the other one of its repository comes, and it is said",
      about("work/busy")[1].get("work.py") == "hours of it, and more" and about("work/busy-2")[1].get("more.py") == "newer, too" and "it can't" in " ".join(kept.trouble), about("work/busy"), about("work/busy-2"), *kept.trouble)
kept.fetch()
check("and next time it does", about("work/busy")[1].get("work.py") == "newer" and not kept.trouble, *kept.trouble)

# A git that is killed has said nothing: what it did not name is not taken for gone.
files = lambda: {x: open(f"{HOME}/{K}/{spare.MADE}/{x}", "rb").read() for x in os.listdir(f"{HOME}/{K}/{spare.MADE}") if x.startswith("work%2Fapp.")}
for i, dies in enumerate((("refs/stash^{commit}",), ("HEAD^{commit}", app), ("--get-regexp",), ("symbolic-ref", app), ("refs/heads",), ("update-index",), ("write-tree",), ("commit-tree",), ("bundle",))):
    had = files()
    write("work/app/n e w", f"new, {i}"), in_here(dies=dies)
    said, now_ = " ".join(kept.trouble), about("work/app")[1].get("n e w")
    kept.fetch()
    check(f"git is killed at {dies[0]}: what was kept stays, it is said, and next time it comes", "killed" in said and now_ != f"new, {i}" and {*had} == {*files()} and not kept.trouble and about("work/app")[1]["n e w"] == f"new, {i}", said, now_, *kept.trouble)
    check("  with its stashes, branches and remotes", (x := json.loads(files()["work%2Fapp.json"]))["remotes"] == {"origin": "hub:app.git"} and len(x["branches"]) == 3 and x["checkouts"][0]["branch"] == "feature" and "refs/stashes/1" in sh(f"git bundle list-heads {HOME}/{K}/{spare.MADE}/work%2Fapp.bundle"), x)
if os.getuid():
    write("work/plans/closed/x", "x"), os.chmod(f"{THERE}/work/plans/closed", 0)
    kept.fetch()
    check("a folder that can't be read is said", "plans/closed: Permission denied" in " ".join(kept.trouble), *kept.trouble)
    os.chmod(f"{THERE}/work/plans/closed", 0o755), shutil.rmtree(f"{THERE}/work/plans/closed"), kept.fetch()

# A hard reset takes away what is not on the disk yet, so nothing gets its name before it is. And what one left half empty here comes again.
C = ".codex/sessions/2026/12/29/r.jsonl"
forced, named, usual = set(), {}, (os.fsync, os.replace, spare.force_all)
spare.force_all = lambda folder: (forced.update(glob.glob(f"{folder}/tmp*")), usual[2](folder))[1]
os.fsync = lambda fd: (forced.add(os.readlink(f"/proc/self/fd/{fd}")), usual[0](fd))[1]
os.replace = lambda a, b: (named.update({os.path.basename(b): a in forced}), usual[1](a, b))[1]
write("work/app/n e w", "once more"), write("work/plans/z", "z again"), write(C, home(C) + "and on\n"), os.remove(f"{HOME}/{K}/machine")
in_here()
os.fsync, os.replace, spare.force_all = usual
check("what gets a name is on the disk", all(named.values()) and {*named} >= {"work%2Fapp.bundle", "work%2Fapp.json", "list.json", "machine", "z"} and f"{HOME}/{C}" in forced and home(C).endswith("and on\n") and not kept.trouble, named, *kept.trouble)
cut = {x: open(f"{HOME}/{x}", "rb").read() for x in (f"{K}/work/plans/z", f"{K}/{spare.MADE}/work%2Fapp.bundle", f"{K}/{spare.MADE}/work%2Fapp.json", C)}
[os.truncate(f"{HOME}/{x}", i * 3) for i, x in enumerate(cut)]
kept.fetch()
check("what a hard reset cut here comes again", cut == {x: open(f"{HOME}/{x}", "rb").read() for x in cut} and not kept.trouble, *kept.trouble)
os.remove(f"{HOME}/{C}"), kept.fetch()
check("a chat that somebody deleted here does not", home(C) is None and not kept.trouble, *kept.trouble)
write(C, cut[C].decode(), HOME)

# Checkouts that `git worktree list` does not name.
sh("mv busy-2 busy-moved && cp -r busy-moved busy-copied", f"{THERE}/work")
sh(f"git clone -q --separate-git-dir {THERE}/elsewhere/apart.git hub:app.git apart && git -C apart worktree add -q ../apart-2 -b apart-2", f"{THERE}/work")
sh("git init -q outer && cd outer && git -c protocol.file.allow=always submodule --quiet add hub:app.git sub && git commit -qm sub && git -C sub worktree add -q ../../sub-2 -b sub-2", f"{THERE}/work")
new = ("busy-moved", "busy-copied", "apart", "apart-2", "outer/sub", "sub-2")
[write(f"work/{x}/work.py", f"in {x}") for x in new]
kept.fetch()
check("moved, copied, apart from its repository, a submodule: each is here with its work", [about(f"work/{x}")[1].get("work.py") for x in new] == [f"in {x}" for x in new] and not kept.trouble, [about(f"work/{x}")[0] for x in new], *kept.trouble)

# A remote that is a folder on that machine is gone with it.
sh("git clone -q hub:app.git first && cd first && git checkout -qb topic && echo 1 > t && git add . && git commit -qm 'topic, first way' && git clone -q . ../second 2>/dev/null && echo 2 > t && git commit -qa --amend -m 'topic, better' && git reflog expire --expire=now --all", f"{THERE}/work")
sh("echo mine > mine && git add . && git commit -qm 'on the first way' && git remote add beside ../first && git remote add 'by-file' file:///nowhere/x.git", f"{THERE}/work/second")
write("work/second/work.py", "uncommitted")
# (Most clones leave files out until they are needed, and a clone of such a one can't pack them.)
sh("git clone -q --filter=blob:none hub:part.git half && git clone -q half a-clone-of-half && cd a-clone-of-half && echo mine > mine && git add mine && git commit -qm 'a day of work' && echo changed > mine", f"{THERE}/work")
write("work/a-clone-of-half/work.py", "uncommitted")

# A folder that was a repository and is none any more; and one whose place another repository's checkout has now.
sh("git clone -q hub:app.git report && git init -q zold && cd zold && echo o > o && git add . && git commit -qm old && git worktree add -q ../fix -b fix && echo old > ../fix/x", f"{THERE}/work")
kept.fetch()
sh("rm -rf report/.git zold fix && echo 'three weeks' > report/a && git init -q znew && cd znew && echo n > n && git add . && git commit -qm new && git worktree add -q ../fix -b fix && echo today > ../fix/x", f"{THERE}/work")
kept.fetch()
check("all of that is copied", not kept.trouble, *kept.trouble)

# What one that was killed left; and two at once.
os.makedirs(f"{THERE}/{spare.MADE}/tmpkilled"), write(f"{K}/tmpkilled", "x", HOME)
kept.fetch()
check("nothing is left by one that was killed", not glob.glob(f"{THERE}/{spare.MADE}/tmp*") + glob.glob(f"{HOME}/{K}/tmp*"))
slow_one = subprocess.Popen([sys.executable, "-c", f"import fcntl, time; f = open('{THERE}/{spare.MADE}.lock', 'w'); fcntl.flock(f, fcntl.LOCK_EX); print(flush=True); time.sleep(1.5)"], stdout=subprocess.PIPE)
slow_one.stdout.readline()
second = time.time()
kept.fetch()
check("one at a time there", slow_one.wait(9) == 0 and time.time() - second > 1 and not kept.trouble, *kept.trouble)

# -- that machine is gone ---------------------------------------------------------------------------
os.rename(f"{T}/there", f"{T}/gone")
again = f"{T}/again"


def restore(*where):
    """(what it prints)"""
    with contextlib.redirect_stdout(io.StringIO()) as out:
        spare.restore(*where)
    return out.getvalue()


said = restore(again)
trouble = [x for x in said.split("\n") if "NOT whole" in x]
check("all of it is back but the remotes that are dead", len(trouble) == 2 and "127.0.0.1" in trouble[0] and "Could not read from remote" in trouble[1], said)
check("what was deleted there is back on its own", "work/names/a--b (deleted there)" in said and f"{again}/deleted-there" in said and not os.path.exists(f"{again}/work/names/a--b"), said)
for x, was in before.items():
    now_ = looks(f"{again}/{'deleted-there/' * (x == 'work/names/a--b')}{x}")
    if x == "work/app":  # (what was staged is no longer; what is ignored is made again)
        was = (sh("git reset -q", f"{T}/gone/home/rounak/{x}"), looks(f"{T}/gone/home/rounak/{x}"))[1].replace("\nx.log", "")
    if x == "work/group/behind":  # (its branch was behind its remote, and is so again)
        check("it was behind", sh("git rev-list --count HEAD..origin/main", f"{again}/{x}") == "1")
        was = was.replace("origin/main\n", "origin/main [behind 1]\n", 1)
    if x in ("work/sparse", "work/renames"):  # (in the middle of a merge: the files are as they were, the merge itself is not)
        was, now_ = ([y for y in z.split("\n") if re.match(r"##|refs/|[0-9a-f]{40}", y)] for z in (was, now_))
        check(f"and its files: {x}", all(open(f"{T}/gone/home/rounak/{x}/{y}").read() == open(f"{again}/{x}/{y}").read() for y in ("in/a", "wzy"[0], "z", "y") if os.path.exists(f"{T}/gone/home/rounak/{x}/{y}")))
    check(f"back as it was: {x}", now_ == was, was, "---", now_)
has = lambda path: open(f"{again}/{path}").read().strip() if os.path.exists(f"{again}/{path}") else None
check("a clone of a clone, with what only its first one had", sh("git log --format=%s", f"{again}/work/second").splitlines()[:2] == ["on the first way", "topic, first way"] and has("work/second/work.py") == "uncommitted" and sh("git remote", f"{again}/work/second").split() == ["beside", "by-file", "origin"], sh("git log --format=%s", f"{again}/work/second"))
check("a clone of one that had left files out", sh("git log --format=%s", f"{again}/work/a-clone-of-half").splitlines()[0] == "a day of work" and has("work/a-clone-of-half/mine") == "changed" and has("work/a-clone-of-half/work.py") == "uncommitted", said)
check("work that went on without its repository", has("work/report/a") == "three weeks" and not os.path.exists(f"{again}/work/report/.git") and has("deleted-there/work/report/a") == "one", has("work/report/a"))
check("a place that is another one's now", has("work/fix/x") == "today" and has("deleted-there/work/fix/x") == "old" and not os.path.exists(f"{again}/work/fix.loose"), has("work/fix/x"))
check("and those that were moved or copied", [has(f"work/{x}/work.py") for x in new] == [f"in {x}" for x in new], [has(f"work/{x}/work.py") for x in new])
tags = sh("git for-each-ref --format='%(refname) %(objecttype)' refs/tags; git log -1 --format=%s before-rebase", f"{again}/work/group/behind")
check("a tag on what nothing else has, and one that was never pushed", tags == "refs/tags/before-rebase commit\nrefs/tags/mine tag\nbefore", tags)
check("a bare one", sh("git log -1 --format=%s main && git rev-parse --is-bare-repository", f"{again}/work/bare.git") == "new\ntrue")
check("a file that can be run", os.access(f"{again}/.cache/claude-ptc/run.sh", os.X_OK))
try:
    said = restore(again)
except SystemExit as e:
    said = str(e)
check("never over what is there", "has something in it" in said, said)
check("loose files are back", open(f"{again}/work/plans/a/b.md").read() == "loose too\n" and open(f"{again}/work/notes.txt").read() == "loose")

# -- a new machine is in its place: there it all comes back by itself, where it was ---------------------
NEW, THEN, SPARE = f"{T}/new/home/rounak", f"{T}/home-then", f"{sys.executable} -B {os.path.abspath('spare.py')}"
sh(f"cp -a {HOME} {THEN} && mkdir -p {NEW}/work/plans/a {NEW}/{W}", T)
os.environ["HOME"] = THEN  # (this home once more, so that what follows finds its own as it was)
spec = importlib.util.spec_from_file_location("then", "spare.py")
spec.loader.exec_module(then := importlib.util.module_from_spec(spec))
os.environ["HOME"], started = HOME, []


def at_new(command, f, most, timeout=60, given=b""):
    if "lend-spare again" in command:
        return started.append(1) or 0  # (it goes on there by itself; here `go_on` below)
    command = command.replace("nice -n 19 lend-spare", SPARE)
    done = subprocess.run(command, shell=True, cwd=NEW, env=os.environ | {"HOME": NEW}, capture_output=True, **({"input": given} if isinstance(given, bytes) else {"stdin": given}))
    if done.returncode:
        raise ValueError(done.stderr.decode())
    f.write(done.stdout[:most])
    return len(done.stdout[:most])


def go_on(kill_at=None):
    p = subprocess.Popen([*SPARE.split(), "again"], cwd=NEW, env=os.environ | {"HOME": NEW}, start_new_session=True, stderr=subprocess.PIPE)
    while kill_at and p.poll() is None:
        with contextlib.suppress(OSError, ValueError), open(f"{NEW}/{spare.LAST}/state.json") as f:
            if json.load(f).get(kill_at) == "doing":
                os.killpg(p.pid, signal.SIGKILL)
    return p.communicate()[1].decode()


write("work/plans/a/b.md", "written there since", NEW)
sh("git init -q report-2 && git init -q lonely && echo mine > lonely/mine", f"{NEW}/work")
new_one = then.Spare(at_new)
check("a machine that isn't new is owed nothing", new_one.give_back() is None)
new_one.fetch()
check("a new one is owed the work of the last", os.path.exists(f"{THEN}/{K}/owed") and not new_one.trouble, *new_one.trouble)
said = new_one.give_back()
check("it gets the copy, and begins", "waiting" in said and started == [1], said)
check("the chats, where they were", open(f"{NEW}/{W}/moved.jsonl").read() == "x" * 9000 + "\nand on\n" and os.path.exists(f"{NEW}/{W}-byoc/s2/subagents/agent-1.jsonl") and os.path.exists(f"{NEW}/{C}") and not os.path.exists(f"{NEW}/{P}"))
go_on(kill_at="work%2Fapp")
check("it is ended in the middle: it says how far it is, and begins again", "coming back" in (said := new_one.give_back()) and len(started) == 2 and os.path.exists(f"{THEN}/{K}/owed"), said)
wrong = go_on()
said = new_one.give_back()
check("all of it is there again but the remotes that are dead", said.startswith("its work is there again") and said.count("NOT whole") == 1 and "work/merged" in said and not wrong and new_one.give_back() is None, said, wrong)
for x in sorted({*before, *(f"work/{x}" for x in (*new, "second", "a-clone-of-half", "first", "fix", "znew", "outer"))} - {"work/names/a--b", "work/lonely"}):
    check(f"there as it was: {x}", (a := looks(f"{NEW}/{x}")) == (b := looks(f"{again}/{x}")), b, "---", a)
check("nothing that was deleted there", not os.path.exists(f"{NEW}/work/names/a--b") and not os.path.exists(f"{NEW}/deleted-there"))
check("nothing over what is there already", open(f"{NEW}/work/plans/a/b.md").read() == "written there since" and os.listdir(f"{NEW}/work/lonely") != [] and open(f"{NEW}/work/lonely/mine").read() == "mine\n" and not os.path.exists(f"{NEW}/work/lonely/l"))
check("a loose file that can be run", os.access(f"{NEW}/.cache/claude-ptc/run.sh", os.X_OK) and open(f"{NEW}/work/notes.txt").read() == "loose" and not glob.glob(f"{NEW}/**/*.part", recursive=True))
new_one.fetch()
check("and what only it has now is copied again", not new_one.trouble and {"work%2Fapp.bundle", "work%2Fsecond.bundle"} <= {*os.listdir(f"{THEN}/{K}/{spare.MADE}")}, *new_one.trouble)
for i in range(3):  # (one new machine after another: a copy that went over whole makes room)
    write(".local/share/lend/machine", str(i) * 32, NEW)
    new_one.fetch(), write(f"{open(f'{THEN}/{K}/owed').read().removeprefix(THEN + '/')}/given", "x", THEN), os.remove(f"{THEN}/{K}/owed")
check("there is always room for the next one", not new_one.trouble and open(f"{THEN}/{K}/machine").read() == "2" * 32 and len(glob.glob(f"{THEN}/{K}.*")) == 2, *new_one.trouble)

# -- what a dishonest other side could say ----------------------------------------------------------
os.makedirs(f"{HOME}/.ssh")
os.symlink(f"{HOME}/.ssh", f"{HOME}/.claude/projects/-home-rounak-work-link")
names = ["../x", "/etc/x", ".ssh/authorized_keys", "work/../../x", "work/../.ssh/x", f"{W}/../../../.ssh/a.jsonl", ".bashrc", f"{W}-link/a.jsonl", f"{W}/x.sh", f"{P}/a.jsonl", ".codex/config.toml",
         ".claude/settings.json", "work/a\nb", "", ".", "work", 5, None, ["work/x"], ".local/share/lend/spare", ".local/share/other", f"{W}/memory/x.md",
         "work/tool/.git/config", "work/.git", "work/tool/HEAD", ".cache/claude-ptc/x.git/HEAD", ".local/share/lend/machine", ".local/share/lend/from-there/list.json"]
lie = lambda lines, content, machine=this: lambda command, f, most, timeout=60: f.write("".join(json.dumps(x) + "\n" for x in [{"machine": machine}, *lines]).encode()[:most] if "lend-spare" in command else content[:most])
inside = lambda: {f"{d}/{x}" for d, _, fs in os.walk(HOME) for x in fs if not d.startswith(f"{HOME}/{K}")}
had = inside()
liar = spare.Spare(lie([[x, 3, 1, 0] for x in names] + [7, None, [], ["work/a", -5, 1, 0], ["work/a", 3, 1 << 70, 0], ["work/a", "3", 1, 0], ["work/a", 3.5, 1, 0], ["work/a", 3, 1], ["work/a"], {}, ["work/fine", 3, 1, 0], "all"], b"ooo"))
came = liar.fetch()
check("names that lead elsewhere", came == 1 and inside() == had and not os.path.exists(f"{T}/x") and os.listdir(f"{HOME}/.ssh") == [], came, inside() - had)
liar = spare.Spare(lie([["work/more", 10, 1, 0], "all"], b"y" * 100000))
liar.fetch()
check("more than announced", os.path.getsize(f"{HOME}/{K}/work/more") == 10)
room, spare.room = spare.room, lambda size=0: False
try:
    spare.Spare(lie([["work/late", 10, 1, 0], "all"], b"y" * 10)).fetch()
    check("a full disk", False)
except ConnectionError as e:
    check("a full disk", "nearly full" in str(e) and not os.path.exists(f"{HOME}/{K}/work/late"))
spare.room = room
most, spare.MOST = spare.MOST, 25
liar = spare.Spare(lie([["work/more", 10, 2, 0], ["work/much", 10, 1, 0], ["work/fine", 3, 1, 0], "all"], b"y" * 10))
liar.fetch()
check("more than the copy may take", "no room for work/much" in " ".join(liar.trouble) and not os.path.exists(f"{HOME}/{K}/work/much") and os.path.exists(f"{HOME}/{K}/work/fine"), liar.trouble)
spare.MOST = most
spare.MANY, many = 3, spare.MANY
liar.fetch()
check("more files than it may have", "no room for work/much" in " ".join(liar.trouble), liar.trouble)
spare.MANY = many

# A folder gives way to a file: what was in it stays for as long as anything that is gone.
spare.Spare(lie([["work/folder/a", 3, 1, 0], ["work/folder/b/c", 3, 1, 0], "all"], b"abc")).fetch()
spare.Spare(lie([["work/folder", 3, 2, 0], "all"], b"new")).fetch()
aside = [x for x in os.listdir(f"{HOME}/{K}/work") if x.startswith("folder.was-")]
check("a file where a folder was: the folder is only put aside", home(f"{K}/work/folder") == "new" and len(aside) == 1 and home(f"{K}/work/{aside[0]}/b/c") == "abc", os.listdir(f"{HOME}/{K}/work"))
check("and is known by its new name", {f"work/{aside[0]}/a", f"work/{aside[0]}/b/c"} <= set(json.load(open(f"{HOME}/{K}/list.json"))))

# What a description from there could try during a restore.
os.makedirs(f"{T}/evil/{spare.MADE}")
sh(f"""git init -q {T}/bad && cd {T}/bad && ln -s ../../.. out && echo x > x && git add . && git commit -qm bad && git update-ref refs/now/x HEAD && git checkout -q --orphan other && echo other > x && git commit -qam other &&
   git replace main other && git checkout -q main && GIT_NO_REPLACE_OBJECTS=1 git bundle create -q {T}/evil/{spare.MADE}/bad.bundle --all""", T)
at = sh("git rev-parse HEAD", f"{T}/bad")
good = {"path": "work/bad", "branch": "main", "head": at, "now": at, "bare": False}
tale = lambda *checkouts, **more: {"remotes": {}, "branches": {"refs/heads/main": at}, "tags": {}, "follows": {}, "bundle": True, "checkouts": [good, *checkouts]} | more
outside = lambda: {f"{d}/{x}" for d, _, fs in os.walk(T) for x in fs if not d.startswith((f"{T}/evil", f"{T}/into"))}
had = outside()
for what, about in {"a path that leads out": tale({**good, "path": "../elsewhere-now"}), "one through a link that came with it": tale({**good, "path": "work/bad/out/elsewhere-now"}), "the first one": {**tale(), "checkouts": [{**good, "path": ".."}]},
                    "into a repository": tale({**good, "path": "work/bad/.git/hooks"}), "a remote that is a command": tale(remotes={"x": f"ext::touch {T}/ran"}), "one that is an option": tale(remotes={"x": f"--upload-pack=touch {T}/ran"}),
                    "a name that is an option": tale(remotes={f"--upload-pack=touch {T}/ran": "/x"}), "a branch that is none": tale(branches={"refs/now/../../config": at}), "a commit that is none": tale(branches={"refs/heads/main": "--stdin"}),
                    "a setting": tale(follows={"main": {"remote": f"ext::touch {T}/ran", "merge": "refs/heads/main"}, "x.y\n[core]": {"remote": ".", "merge": "refs/heads/x"}}), "nonsense": [1], "more nonsense": {"checkouts": []}, "none": 5}.items():
    json.dump(about, open(f"{T}/evil/{spare.MADE}/bad.json", "w"))
    shutil.rmtree(f"{T}/into", ignore_errors=True)
    said = restore(f"{T}/into", f"{T}/evil")
    check(f"restoring {what}", outside() == had and ("NOT whole" in said or what == "a setting"), said, outside() - had)
json.dump(tale(), open(f"{T}/evil/{spare.MADE}/bad.json", "w"))
shutil.rmtree(f"{T}/into", ignore_errors=True)
said = restore(f"{T}/into", f"{T}/evil")
check("an honest one after all that, and nothing of it that isn't asked for", "NOT" not in said and sh("git for-each-ref --format='%(refname)'", f"{T}/into/work/bad") .split() == ["refs/heads/main", "refs/heads/other"], said, sh("git for-each-ref", f"{T}/into/work/bad"))

# -- what is gone there --------------------------------------------------------------------------------
listed = json.load(open(f"{HOME}/{K}/list.json"))
for x in listed.values():
    x[2] -= 31 * 86400
json.dump(listed, open(f"{HOME}/{K}/list.json", "w"))
cut = spare.Spare(lie([["work/fine", 3, 1, 0]], b""))
cut.fetch()
check("a list that was cut off: nothing goes, and it is said", os.path.exists(f"{HOME}/{K}/work/notes.txt") and "cut off" in " ".join(cut.trouble), cut.trouble)
spare.MOST = 1
spare.Spare(lie([["work/fine", 3, 1, 0], ["work/more", 99, 9, 0], "all"], b"")).fetch()
spare.MOST = most
check("one that is still there but can't be brought does not go", os.path.exists(f"{HOME}/{K}/work/more"))
check("gone there for a month: goes here", not os.path.exists(f"{HOME}/{K}/work/notes.txt") and os.path.exists(f"{HOME}/{K}/work/fine"))
check("but no chat does", home(f"{W}/moved.jsonl") and home(f"{W}-byoc/s2/subagents/agent-1.jsonl") and home(f"{K}/{W}/both.jsonl"))
check("and so does what was put aside", not [x for x in os.listdir(f"{HOME}/{K}/work") if x.startswith("folder.was-") for _ in glob.glob(f"{HOME}/{K}/work/{x}/**/*", recursive=True) if os.path.isfile(_)])

# A new machine there, with an empty disk: it does not write over what the last one had, and neither does a third.
write("work/first", "of the first", f"{HOME}/{K}")
for i, content in enumerate((b"two", b"3rd"), 1):
    liar = spare.Spare(lie([["work/first", 3, 9, 0], "all"], content, machine=str(i) * 32))
    liar.fetch()
    check(f"another machine there: the copy of the one before stays ({i})", home(f"{K}/work/first") == content.decode() and home(f"{K}.{i}/work/first") == ("of the first", "two")[i - 1] and not liar.trouble, liar.trouble)
for machine in ("4" * 32, "../../x", None, 5):
    try:
        said = spare.Spare(lie([["work/first", 3, 10, 0], "all"], b"4th", machine=machine)).fetch()
    except ValueError as e:
        said = str(e)
    check(f"and no more than two of them: {machine!r:.12}", "nothing" in str(said) and home(f"{K}/work/first") == "3rd", said)
said = restore(f"{T}/of-the-first", f"{HOME}/{K}.1")
check("an earlier one's can be restored", open(f"{T}/of-the-first/work/first").read() == "of the first")
for nothing in (f"{T}/nowhere", T):
    try:
        said = restore(f"{T}/of-nothing", nothing)
    except SystemExit as e:
        said = str(e)
    check("nothing is no copy", said == f"nothing is kept in {nothing}", said)
said = restore(f"{T}/of-the-last")
check("and is named when the last one's is", f"{K}.1" in said and f"{K}.2" in said, said)
check("nothing half-done is left", not [x for x in os.listdir(f"{HOME}/{K}") if x.startswith("tmp")], os.listdir(f"{HOME}/{K}"))

shutil.rmtree(T, ignore_errors=True)
sys.exit(f"{len(bad)} bad: {bad}" if bad else print("all right"))
