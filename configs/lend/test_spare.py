"""python3 test_spare.py: work on another computer, which is then gone. What only it had must come back from here."""
import contextlib, glob, io, json, os, re, shutil, subprocess, sys, tempfile, time, urllib.parse

T = tempfile.mkdtemp()
THERE, HOME, HUB = f"{T}/there/home/rounak", f"{T}/home", f"{T}/hub"
os.environ |= {"HOME": HOME, "GIT_CONFIG_GLOBAL": f"{T}/gitconfig"}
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
sh(f"git clone -q {HUB}/app.git app 2>/dev/null; cd app && echo one > a && echo '*.log' > .gitignore && git add . && git commit -qm one && git push -q origin main", f"{THERE}/work")
app = f"{THERE}/work/app"
sh("git checkout -qb feature && echo two > b && git add . && git commit -qm two", app)  # a commit that was never pushed
sh("echo stashed >> a && git stash push -qm 'a name of its own' && echo again >> b && git stash -q", app)
sh("echo changed >> a && rm b && echo staged > c && git add c && echo new > 'n e w' && ln -s a link && echo noise > x.log && mkdir -p deep/er && echo d > deep/er/d", app)
sh(f"git worktree add -q -b other {THERE}/elsewhere/tree main && echo w >> {THERE}/elsewhere/tree/a", app)
sh("git worktree add -q --detach ../loose-head main && cd ../loose-head && echo h > h && git add h && git commit -qm 'on no branch'", app)
sh(f"git clone -q {HUB}/app.git group/clean && git clone -q {HUB}/app.git group/behind && cd group/clean && echo p > p && git add p && git commit -qm pushed && git push -q", f"{THERE}/work")
sh("git init -q lonely && cd lonely && echo l > l && git add . && git commit -qm alone && cd .. && git init -q unborn && echo u > unborn/u", f"{THERE}/work")
sh("git init -q app/inner && echo i > app/inner/i", f"{THERE}/work")
# (what only a tag has, and a tag that was never pushed on what was)
sh("git checkout -q main && echo before > rebase && git add rebase && git commit -qm before && git tag before-rebase && git reset -q --hard HEAD~1 && git tag -a mine -m mine", f"{THERE}/work/group/behind")
# (a branch that was merged and is gone from the remote, with a commit on it that was never pushed; and one without)
sh(f"git clone -q {HUB}/app.git merged && cd merged && git checkout -qb gone && echo 1 > 1 && git add . && git commit -qm 1 && git push -qu origin gone && echo 2 > 2 && git add . && git commit -qm 2 "
   "&& git checkout -qb gone-too main && echo 3 > 3 && git add . && git commit -qm 3 && git push -qu origin gone-too && git push -q origin --delete gone && git fetch -q", f"{THERE}/work")
# (a second remote that is dead, with a password in its address, and others without any)
sh("git remote add fork https://me:SECRET@127.0.0.1:1/fork.git && git remote add ssh ssh://git@127.0.0.1:1/x.git && git config remote.nowhere.prune true && git config remote.empty.url ''", f"{THERE}/work/merged")
# (old history that a strict git refuses)
sh(f"""git init -q --bare {HUB}/old.git && git clone -q {HUB}/old.git old 2>/dev/null; cd old && echo o > o && git add o && tree=$(git write-tree) &&
   c=$(printf 'tree %s\\nauthor a <a@example.com> 1 +051800\\ncommitter a <a@example.com> 1 +051800\\n\\nold\\n' $tree | git hash-object -t commit -w --literally --stdin) &&
   git reset -q --hard $c && git push -q origin main && echo n > n && git add n && git commit -qm new""", f"{THERE}/work")
sh("cp -r old old-alone && cd old-alone && git remote remove origin", f"{THERE}/work")
# (clones that leave files out until they are needed: a branch that is gone from the remote, one with a commit of mine on it, and a sparse one in the middle of a merge)
sh(f"""git init -q --bare {HUB}/part.git && git -C {HUB}/part.git config uploadpack.allowFilter true && git clone -q {HUB}/part.git {T}/other 2>/dev/null; cd {T}/other &&
   mkdir in out && echo 1 > in/a && echo 1 > out/b && git add . && git commit -qm 1 && git push -q origin main && git checkout -qb theirs && for i in 2 3 4; do echo $i > out/b; git commit -qam $i; done && git push -q origin theirs &&
   git checkout -q main && echo main > in/a && echo main > out/b && echo main > out/new && git add . && git commit -qm main""", THERE)
sh(f"""git clone -q --filter=blob:none file://{HUB}/part.git part && cd part && git checkout -q theirs && git checkout -qb on-theirs && echo mine > mine && git add mine && git commit -qm mine && git checkout -q main &&
   git -C {T}/other push -q origin main :theirs && git worktree add -q --no-checkout ../sparse -b sparse && cd ../sparse && git sparse-checkout set in && git checkout -q sparse && echo sparse > in/a && git commit -qam sparse &&
   git fetch -q --prune && ! git merge -q origin/main 2>/dev/null >&2""", f"{THERE}/work")
# (two files renamed to one name, unresolved)
sh("""git init -q renames && cd renames && seq 9 > x && seq 20 30 > y && git add . && git commit -qm 1 && git checkout -qb b && git mv x z && git commit -qam b && git checkout -q main && git mv x w && git commit -qam a && ! git merge -q b >/dev/null 2>&1""", f"{THERE}/work")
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
                                             "work/old", "work/old-alone", "work/part", "work/sparse", "work/renames", "work/names/a--b", "work/names/a/b")}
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
                                                     "work/part", "work/renames", "work/names/a--b", "work/names/a/b", "work/bare.git"}, made(".json"))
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
check("all of it is back but the remotes that are dead", len(trouble) == 2 and all("127.0.0.1" in x for x in trouble), said)
for x, was in before.items():
    now_ = looks(f"{again}/{x}")
    if x == "work/app":  # (what was staged is no longer; what is ignored is made again)
        was = (sh("git reset -q", f"{T}/gone/home/rounak/{x}"), looks(f"{T}/gone/home/rounak/{x}"))[1].replace("\nx.log", "")
    if x == "work/group/behind":  # (its branch was behind its remote, and is so again)
        check("it was behind", sh("git rev-list --count HEAD..origin/main", f"{again}/{x}") == "1")
        was = was.replace("origin/main\n", "origin/main [behind 1]\n", 1)
    if x in ("work/sparse", "work/renames"):  # (in the middle of a merge: the files are as they were, the merge itself is not)
        was, now_ = ([y for y in z.split("\n") if re.match(r"##|refs/|[0-9a-f]{40}", y)] for z in (was, now_))
        check(f"and its files: {x}", all(open(f"{T}/gone/home/rounak/{x}/{y}").read() == open(f"{again}/{x}/{y}").read() for y in ("in/a", "wzy"[0], "z", "y") if os.path.exists(f"{T}/gone/home/rounak/{x}/{y}")))
    check(f"back as it was: {x}", now_ == was, was, "---", now_)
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
said = restore(f"{T}/of-the-last")
check("and is named when the last one's is", f"{K}.1" in said and f"{K}.2" in said, said)
check("nothing half-done is left", not [x for x in os.listdir(f"{HOME}/{K}") if x.startswith("tmp")], os.listdir(f"{HOME}/{K}"))

shutil.rmtree(T, ignore_errors=True)
sys.exit(f"{len(bad)} bad: {bad}" if bad else print("all right"))
