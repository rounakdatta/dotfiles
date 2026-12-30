"""python3 test_moving.py: a work computer that is signed in to things and has chats, and then another machine in its place."""
import contextlib, io, json, os, shutil, sqlite3, subprocess, sys, tempfile, time

T = tempfile.mkdtemp()
HOME, FIRST, SECOND = f"{T}/home", f"{T}/first", f"{T}/second"
os.environ["HOME"] = HOME
[os.makedirs(x) for x in (HOME, FIRST, SECOND, f"{T}/bin")]
with open(f"{T}/bin/pkill", "w") as f:  # (never the real one: it would stop the Paseo of whoever tests)
    f.write(f'#!/bin/sh\necho "$*" >> {T}/killed\ncase "$*" in *TERM*) kill -9 $PPID;; esac\n')
os.chmod(f"{T}/bin/pkill", 0o755)
PATH = f"{T}/bin:{os.environ['PATH']}"
assert shutil.which("pkill", path=PATH) == f"{T}/bin/pkill"
sys.dont_write_bytecode = True
import moving

bad, there, cut = [], [FIRST], []


def check(what, right, *seen):
    print("ok  " if right else "BAD ", what, "" if right else seen, flush=True)
    right or bad.append(what)


def write(path, content, home=FIRST, mode=0o600):
    os.makedirs(os.path.dirname(f"{home}/{path}"), exist_ok=True)
    with open(f"{home}/{path}", "w") as f:
        f.write(content)
    os.chmod(f"{home}/{path}", mode)


def text(path, home=SECOND):
    with contextlib.suppress(FileNotFoundError), open(f"{home}/{path}", errors="replace") as f:
        return f.read()


def receive(command, f, most, timeout=60, given=b""):
    """What lend.py does over the connection. `cut`: only so many bytes of what is given arrive."""
    body = given if isinstance(given, bytes) else given.read()
    done = subprocess.run(["sh", "-c", command], input=body[:cut[0]] if cut else body, cwd=T, env={"HOME": there[0], "PATH": PATH}, capture_output=True, timeout=60)
    f.write(done.stdout[:most])
    if done.returncode == -9:
        raise ConnectionError("it hung up")
    if done.returncode:
        raise ValueError(done.stderr.decode())
    return len(done.stdout[:most])


def database(home, *words):
    os.makedirs(f"{home}/.paseo", exist_ok=True)
    db = sqlite3.connect(f"{home}/.paseo/paseo.db")
    db.execute("pragma journal_mode=wal"), db.execute("create table if not exists said (x)")
    db.executemany("insert into said values (?)", [(w,) for w in words]), db.commit()
    return db


SIGNED = {".config/gh/hosts.yml": "github", ".azure/msal_token_cache.json": "azure", ".azure/clouds.config": "clouds", ".aws/sso/cache/a b.json": "aws", ".config/gcloud/credentials.db": "google",
          ".claude.json": "trusted", ".claude-seat/.credentials.json": "a seat", ".codex/auth.json": "codex",
          ".local/share/seamless-claude-accounts/profiles/k/keys/claude/api-key": "a key", ".paseo/server-id": "srv_first", ".paseo/daemon-keypair.json": "pair",
          ".paseo/agents/home-x-work/1.json": "a chat", ".paseo/plugin-settings/seats/preferences.json": "as I like it"}
NOT = {".ssh/id": "SECRET", ".config/gh/other/hosts.yml": "SECRET", ".paseo/daemon.log": "noise", ".bash_history": "SECRET"}
for name, content in (SIGNED | NOT).items():
    write(name, content)
os.symlink(f"{FIRST}/.ssh/id", f"{FIRST}/.azure/link.json")
db = database(FIRST, "hello")  # (it stays open, as Paseo keeps it)

m = moving.Moving(receive)
check("the first machine ever is not a new one", m.arrive() is False and not os.path.exists(f"{T}/killed"))
m.keep()
kept = lambda name: text(name, moving.KEPT)
check("what it is signed in to is here", all(kept(n) == c for n, c in SIGNED.items()), [n for n, c in SIGNED.items() if kept(n) != c])
check("and nothing else", not any("SECRET" in open(f"{d}/{f}", errors="replace").read() for d, _, fs in os.walk(moving.KEPT) for f in fs) and kept(".paseo/daemon.log") is None)
check("only I can read it", not any(os.stat(f"{d}/{f}").st_mode & 0o77 for d, _, fs in os.walk(moving.KEPT) for f in fs) and not os.stat(moving.KEPT).st_mode & 0o77)
check("what was said in the chats too", os.path.getsize(f"{moving.KEPT}/.paseo/paseo.db.gz") > 100)

asked = []
real, m.receive = m.receive, lambda command, *a: asked.append(command) or real(command, *a)
m.keep()
check("nothing changed: nothing comes", len(asked) == 1, len(asked))
write(".config/gh/hosts.yml", "github, renewed")
os.remove(f"{FIRST}/.codex/auth.json")
m.keep()
check("a change comes", kept(".config/gh/hosts.yml") == "github, renewed")
check("what is gone there stays for a day", kept(".codex/auth.json") == "codex")
m.receive = real

# -- another machine --------------------------------------------------------------------------------
there[0] = SECOND
write(".local/state/door/sshd_config", "a work computer", SECOND)
write(".claude.json", "what its first start made", SECOND)
write(".paseo/server-id", "srv_second", SECOND)
write(".keep", "its own", SECOND)
other = database(SECOND, "nothing")
os.chmod(SECOND, 0o1757), os.chmod(f"{SECOND}/.paseo", 0o750)
cut.append(3000)
try:
    went = moving.Moving(receive).arrive()
except (ValueError, ConnectionError) as e:
    went = str(e)
check("cut off on the way: nothing there has changed", "part" in str(went) and text(".claude.json") == "what its first start made" and text(".paseo/server-id") == "srv_second", went)
check("and nothing was stopped, and nothing is left", not os.path.exists(f"{T}/killed") and not os.listdir(f"{SECOND}/.cache/lend"))
cut.clear()
os.makedirs(f"{SECOND}/.codex/auth.json/in-the-way")
try:
    went = moving.Moving(receive).arrive()
except (ValueError, ConnectionError) as e:
    went = str(e)
check("stopped halfway: Paseo goes on, and it is still a new one", went is not True and [x.split()[0] for x in open(f"{T}/killed")] == ["-STOP", "-CONT"] and text(".paseo/agents/home-x-work/1.json"), went)
shutil.rmtree(f"{SECOND}/.codex"), os.remove(f"{T}/killed")
n = moving.Moving(receive)
check("a new machine gets it", n.arrive() is True)
check("all of it", all(text(x) == ("github, renewed" if "gh/" in x else c) for x, c in SIGNED.items()), [x for x, c in SIGNED.items() if text(x) != c])
check("only it can read that", not any(os.stat(f"{SECOND}/{x}").st_mode & 0o77 for x in SIGNED))
check("and what it had besides", text(".keep") == "its own")
check("no folder that was there has changed", [os.stat(f"{SECOND}/{x}").st_mode & 0o7777 for x in ("", ".paseo")] == [0o1757, 0o750])
check("it is the same computer to Paseo", text(".paseo/server-id") == "srv_first")
other.close()
check("with what was said", [x for x, in sqlite3.connect(f"{SECOND}/.paseo/paseo.db").execute("select x from said")] == ["hello"])
said = open(f"{T}/killed").read().split("\n")
check("Paseo is halted first, never wakes up, and all starts anew", [x.split()[0] for x in said if x] == ["-STOP", "-KILL", "-TERM"], said)
check("nothing is left there", not os.listdir(f"{SECOND}/.cache/lend"), os.listdir(f"{SECOND}/.cache/lend"))
os.remove(f"{T}/killed")
check("the next time it is no new one", n.arrive() is False and moving.Moving(receive).arrive() is False)
write(".azure/msal_token_cache.json", "azure, renewed there", SECOND)
n.keep()
check("and from now on it is the one that is kept", kept(".azure/msal_token_cache.json") == "azure, renewed there")

# -- one that has chats is not new, whatever became of its number ------------------------------------
os.remove(f"{SECOND}/.local/share/lend/machine")
write(".claude.json", "days of work", SECOND)
n = moving.Moving(receive)
check("a machine with chats gets nothing", n.arrive() is False and text(".claude.json") == "days of work" and not os.path.exists(f"{T}/killed"))
n.keep()
check("its new number is known then", moving.Moving(receive).met == text(".local/share/lend/machine"))

# -- signed out there ---------------------------------------------------------------------------------
os.remove(f"{SECOND}/.config/gh/hosts.yml")
n.keep()
n.has[".config/gh/hosts.yml"][2] -= 2 * 86400
n.remember(n.met)
third = f"{T}/third"
os.makedirs(third), there.__setitem__(0, third)
check("what it was signed out of for days does not go to the next one", moving.Moving(receive).arrive() is True and text(".config/gh/hosts.yml", third) is None and text(".azure/clouds.config", third) == "clouds")
check("and where there is no door, nothing is ever stopped", not os.path.exists(f"{T}/killed"))

# -- it lies --------------------------------------------------------------------------------------------
number = "0" * 32
says = lambda *lines: lambda command, f, *a: f.write("\n".join(lines).encode())
for what, lines in {"no number": ["x 0", "all", ""], "cut off": [f"{number} 0", "1 1.0 .claude.json"], "nothing": [""]}.items():
    try:
        moving.Moving(says(*lines)).keep()
        check(f"{what}: refused", False)
    except ValueError:
        check(f"{what}: refused", True)
_, _, names, _ = moving.Moving(says(f"{number} 0", "1 1.0 ../../x", "1 1.0 .ssh/id", "1 1.0 .azure/../../x.json", "99999999999 1.0 .claude.json", "1 1.0 .azure/ok.json", "all", "")).look()
check("names that lead elsewhere, and too much of it", list(names) == [".azure/ok.json"], names)

more = [f"33000000 {i}.0 .paseo/agents/x/{i}.json" for i in range(100)]
_, _, names, _ = moving.Moving(says(f"{number} 0", *more, "all", "")).look()
check("many files that are too much together", len(names) == (1 << 30) // 33000000, len(names))
import gzip
bomb = gzip.compress(b"SQLite format 3\0" + bytes(600 << 20), 1)
liar = moving.Moving(lambda command, f, *a: f.write(f"{number} 0\n100 1.0 {moving.DATABASE} \nall\n".encode() if command == moving.LOOK else bomb))
liar.has.pop(moving.DATABASE, None)
was = open(f"{moving.KEPT}/.paseo/paseo.db.gz", "rb").read()
try:
    liar.keep()
    check("a database that unpacks to no end: refused", False)
except ValueError as e:
    check("a database that unpacks to no end: refused, and what was here stays", "larger than it said" in str(e) and open(f"{moving.KEPT}/.paseo/paseo.db.gz", "rb").read() == was and not [x for x in os.listdir(moving.KEPT) if x.startswith("tmp")], e)

shutil.rmtree(T)
print("all right" if not bad else f"{len(bad)} bad: {bad}")
sys.exit(bool(bad))
