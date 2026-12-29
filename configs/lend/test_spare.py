"""python3 test_spare.py: work on another computer, which is then gone. What only it had must come back from here."""
import json, os, shutil, subprocess, sys, tempfile, time

T = tempfile.mkdtemp()
THERE, HOME, HUB = f"{T}/there/home/rounak", f"{T}/home", f"{T}/hub"
os.environ |= {"HOME": HOME, "GIT_CONFIG_GLOBAL": f"{T}/gitconfig"}
with open(f"{T}/gitconfig", "w") as f:
    f.write("[user]\nname = me\nemail = me@example.com\n[init]\ndefaultBranch = main\n[protocol \"file\"]\nallow = always\n")
[os.makedirs(x) for x in (THERE, HOME, HUB)]
sys.dont_write_bytecode = True
import spare

bad, asked = [], []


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
    command = command.replace("nice -n 19 lend-spare", f"{sys.executable} -B {os.path.abspath('spare.py')}")
    done = subprocess.run(command, shell=True, cwd=THERE, env=os.environ | {"HOME": THERE}, capture_output=True, text=False)
    if done.returncode:
        raise ValueError(done.stderr.decode())
    f.write(done.stdout[:most])
    return len(done.stdout[:most])


def looks(folder):
    """Everything about a checkout that somebody who works in it would miss."""
    return sh("git status --porcelain=v1 -b --untracked-files=all | grep -v '^##'; git diff HEAD 2>/dev/null; git symbolic-ref -q HEAD; git rev-parse -q --verify HEAD; "
              "git for-each-ref --format='%(refname) %(objectname)' refs/heads; git stash list --format=%H; ls -A; true", folder)


# -- there: every kind of work that no remote has ---------------------------------------------------
sh(f"git init -q --bare {HUB}/app.git && git init -q --bare {HUB}/clean.git && mkdir work")
sh(f"git clone -q {HUB}/app.git app 2>/dev/null; cd app && echo one > a && echo '*.log' > .gitignore && git add . && git commit -qm one && git push -q origin main", f"{THERE}/work")
app = f"{THERE}/work/app"
sh("git checkout -qb feature && echo two > b && git add . && git commit -qm two", app)  # a commit that was never pushed
sh("echo stashed >> a && git stash -q && echo again >> b && git stash -q", app)
sh("echo changed >> a && rm b && echo staged > c && git add c && echo new > 'n e w' && ln -s a link && echo noise > x.log && mkdir -p deep/er && echo d > deep/er/d", app)
sh(f"git worktree add -q -b other {THERE}/elsewhere/tree main && echo w >> {THERE}/elsewhere/tree/a", app)
sh("git worktree add -q --detach ../loose-head main && cd ../loose-head && echo h > h && git add h && git commit -qm 'on no branch'", app)
sh(f"git clone -q {HUB}/app.git group/clean && git clone -q {HUB}/app.git group/behind && cd group/clean && echo p > p && git add p && git commit -qm pushed && git push -q", f"{THERE}/work")
sh("git init -q lonely && cd lonely && echo l > l && git add . && git commit -qm alone && cd .. && git init -q unborn && echo u > unborn/u", f"{THERE}/work")
sh("git init -q app/inner && echo i > app/inner/i", f"{THERE}/work")
write("work/notes.txt", "loose")
write("work/plans/a/b.md", "loose too")
write("work/plans/node_modules/x.js", "no")
write(".cache/claude-ptc/run.sh", "echo hi")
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
before = {x: looks(f"{THERE}/{x}") for x in ("work/app", "elsewhere/tree", "work/loose-head", "work/group/clean", "work/group/behind", "work/lonely", "work/unborn", "work/app/inner")}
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
bundles = sorted(x for x in os.listdir(f"{HOME}/{K}/{spare.MADE}") if x.endswith(".bundle"))
check("no bundle where the remote has it all", bundles == ["work--app--inner.bundle", "work--app.bundle", "work--lonely.bundle", "work--unborn.bundle"], bundles)

sh("mv notes.txt n && mkdir notes.txt && mv n notes.txt/inside && rm -r plans/a && echo file > plans/a", f"{THERE}/work")
kept.fetch()
check("a folder where a file was, and the reverse", home(f"{K}/work/notes.txt/inside") == "loose" and home(f"{K}/work/plans/a") == "file\n" and not kept.trouble, *kept.trouble)
sh("mv notes.txt/inside n && rmdir notes.txt && mv n notes.txt && rm plans/a && mkdir plans/a && echo loose too > plans/a/b.md", f"{THERE}/work")
os.remove(f"{HOME}/{K}/.cache/claude-ptc/run.sh")
kept.fetch()
check("back again, with what was lost here", home(f"{K}/work/notes.txt") == "loose" and home(f"{K}/work/plans/a/b.md") and home(f"{K}/.cache/claude-ptc/run.sh") and not kept.trouble, *kept.trouble)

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
check("what was pushed isn't fetched again", kept.fetch() <= 2 and kept.came < 9000, kept.came)

# -- that machine is gone ---------------------------------------------------------------------------
os.rename(f"{T}/there", f"{T}/gone")
again = f"{T}/again"
spare.restore(again)
for x, was in before.items():
    now_ = looks(f"{again}/{x}")
    if x == "work/app":  # (what was staged is no longer; what is ignored is made again)
        was = (sh("git reset -q", f"{T}/gone/home/rounak/{x}"), looks(f"{T}/gone/home/rounak/{x}"))[1].replace("\nx.log", "")
    if x == "work/group/behind":  # (its branch was behind its remote, and is so again)
        check("it was behind", sh("git rev-list --count HEAD..origin/main", f"{again}/{x}") == "1")
    check(f"back as it was: {x}", now_ == was, was, "---", now_)
check("loose files are back", open(f"{again}/work/plans/a/b.md").read() == "loose too\n" and open(f"{again}/work/notes.txt").read() == "loose")

# -- what a dishonest other side could say ----------------------------------------------------------
os.makedirs(f"{HOME}/.ssh")
os.symlink(f"{HOME}/.ssh", f"{HOME}/.claude/projects/-home-rounak-work-link")
names = ["../x", "/etc/x", ".ssh/authorized_keys", "work/../../x", "work/../.ssh/x", f"{W}/../../../.ssh/a.jsonl", ".bashrc", f"{W}-link/a.jsonl", f"{W}/x.sh", f"{P}/a.jsonl", ".codex/config.toml",
         ".claude/settings.json", "work/a\nb", "", ".", "work", 5, None, ["work/x"], ".local/share/lend/spare", ".local/share/other", f"{W}/memory/x.md"]
lie = lambda lines, content: lambda command, f, most, timeout=60: f.write("".join(json.dumps(x) + "\n" for x in lines).encode()[:most] if "lend-spare" in command else content[:most])
inside = lambda: {f"{d}/{x}" for d, _, fs in os.walk(HOME) for x in fs if not d.startswith(f"{HOME}/{K}")}
had = inside()
liar = spare.Spare(lie([[x, 3, 1] for x in names] + [7, None, [], ["work/a", -5, 1], ["work/a", 3, 1 << 70], ["work/a", "3", 1], ["work/a", 3.5, 1], ["work/a"], {}, ["work/fine", 3, 1], "all"], b"ooo"))
came = liar.fetch()
check("names that lead elsewhere", came == 1 and inside() == had and not os.path.exists(f"{T}/x") and os.listdir(f"{HOME}/.ssh") == [], came, inside() - had)
liar = spare.Spare(lie([["work/more", 10, 1], "all"], b"y" * 100000))
liar.fetch()
check("more than announced", os.path.getsize(f"{HOME}/{K}/work/more") == 10)
room, spare.room = spare.room, lambda size=0: False
try:
    spare.Spare(lie([["work/late", 10, 1], "all"], b"y" * 10)).fetch()
    check("a full disk", False)
except ConnectionError as e:
    check("a full disk", "nearly full" in str(e) and not os.path.exists(f"{HOME}/{K}/work/late"))
spare.room = room
most, spare.MOST = spare.MOST, 25
liar = spare.Spare(lie([["work/more", 10, 2], ["work/much", 10, 1], ["work/fine", 3, 1], "all"], b"y" * 10))
liar.fetch()
check("more than the copy may take", "no room for work/much" in " ".join(liar.trouble) and not os.path.exists(f"{HOME}/{K}/work/much") and os.path.exists(f"{HOME}/{K}/work/fine"), liar.trouble)
spare.MOST = most

# -- what is gone there --------------------------------------------------------------------------------
listed = json.load(open(f"{HOME}/{K}/list.json"))
for x in listed.values():
    x[2] -= 31 * 86400
json.dump(listed, open(f"{HOME}/{K}/list.json", "w"))
spare.Spare(lie([["work/fine", 3, 1]], b"")).fetch()
check("a list that was cut off: nothing goes", os.path.exists(f"{HOME}/{K}/work/notes.txt"))
spare.Spare(lie([["work/fine", 3, 1], "all"], b"")).fetch()
check("gone there for a month: goes here", not os.path.exists(f"{HOME}/{K}/work/notes.txt") and os.path.exists(f"{HOME}/{K}/work/fine"))
check("but no chat does", home(f"{W}/moved.jsonl") and home(f"{W}-byoc/s2/subagents/agent-1.jsonl") and home(f"{K}/{W}/both.jsonl"))
check("nothing half-done is left", not [x for x in os.listdir(f"{HOME}/{K}") if x.startswith("tmp")], os.listdir(f"{HOME}/{K}"))

shutil.rmtree(T, ignore_errors=True)
sys.exit(f"{len(bad)} bad: {bad}" if bad else print("all right"))
