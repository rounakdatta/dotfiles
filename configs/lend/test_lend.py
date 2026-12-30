"""python3 test_lend.py: passwords lent from a throwaway store, honestly and dishonestly asked for."""
import contextlib, json, os, shutil, socket, subprocess, sys, tempfile, threading, time

T = tempfile.mkdtemp()
os.environ |= {"HOME": T, "GNUPGHOME": f"{T}/gnupg", "LEND_KEPT": f"{T}/kept", "LEND_RUN": f"{T}/run", "PASSWORD_STORE_DIR": f"{T}/.password-store"}
os.environ.pop("PASSWORD_STORE_GPG_OPTS", None)
for d in ("gnupg", "run", "kept"):
    os.makedirs(f"{T}/{d}", mode=0o700)


def sh(line, given=None):
    return subprocess.run(line, shell=True, input=given, capture_output=True, text=True)


assert not sh("gpg --batch --pinentry-mode loopback --passphrase '' --quick-gen-key throwaway@example.com default default never && pass init throwaway@example.com").returncode
for name, content in {"work/token": "abc\nuser: me\n", "work/other": "two", "bank/main": "SECRET-bank", "Bank": "SECRET-top", "homelab/disk-key": "SECRET-disk"}.items():
    sh(f"pass insert -m {name}", content)
os.symlink(f"{T}/.password-store/bank/main.gpg", f"{T}/.password-store/work/link.gpg")
sys.dont_write_bytecode = True
import lend

lender = lend.Lender()
lender.serve(f"{T}/run/ask.sock")
os.makedirs(f"{T}/bin")
for tool in ("pass", "gopass"):
    os.symlink(os.path.abspath("borrow.py"), f"{T}/bin/{tool}")
os.environ["BORROW_FROM"] = f"{T}/run/ask.sock"
bad = []


def check(what, right, *saw):
    print("ok  " if right else "BAD ", what, "" if right else saw)
    right or bad.append(what)


def other(line, given=None):
    r = sh(f"python3 -B {T}/bin/{line}", given)
    return r.stdout, r.stderr, r.returncode


def asks(name, what="show", body=b"", **more):
    """The question itself, as anything over there could ask it. (the first line of the answer, the content)"""
    s = socket.socket(socket.AF_UNIX)
    s.connect(f"{T}/run/ask.sock")
    with contextlib.suppress(OSError):
        s.sendall(json.dumps({"do": what, "name": name, "bytes": len(body), **more}).encode() + b"\n" + body)
        s.shutdown(socket.SHUT_WR)
    try:
        first, _, content = s.makefile("rb").read().partition(b"\n")
    except ConnectionResetError:  # (it did not want the rest)
        return {"no": "hung up"}, b""
    return json.loads(first), content


def log():
    with open(f"{T}/kept/asked.log") as f:
        return f.read()


got = other("pass show work/token")
check("nothing without the list of what to keep", got[0] == "" and "list" in got[1] and got[2] == 1, got)
sh("pass insert -m lend/never", "# what stays at home\nbank/*\nBank\nhomelab\n")
check("a password", other("pass show work/token") == ("abc\nuser: me\n", "", 0), other("pass show work/token"))
check("the short way", other("pass work/token")[0] == "abc\nuser: me\n")
check("gopass, first line", other("gopass show -o work/token")[0] == "abc\n")
check("gopass, one key", other("gopass show work/token user")[0] == "me\n")
check("one that is not there", "not in the password store" in other("pass show nothing/here")[1])
listing = other("pass ls")[0]
check("the list has no name that stays", "token" in listing and not any(x in listing for x in ("main", "disk", "never", "Bank", "bank")), listing)
check("a folder", "token" in other("pass show work")[0] and "token" in other("pass ls work")[0])
check("find", other("pass find tok")[0] == "work/token\n")
check("find, any of the words", other("pass find tok other")[0].split() == ["work/other", "work/token"], other("pass find tok other"))
for line in ("pass -c work/token", "pass show -c work/token", "pass show --clip work/token", "pass -c2 work/token", "gopass show -c work/token", "pass show -q work/token", "gopass show --qrcode work/token"):
    got = other(line)
    check(f"no password on the screen for {line}", got[0] == "" and "knows no" in got[1] and got[2] == 1, got)
for line in ("generate work/x 20", "rm work/token", "edit work/token", "mv work/token work/x", "cp work/token work/x", "grep abc", "init x", "otp work/token"):
    got = other(f"pass {line}")
    check(f"only at home: {line}", got[0] == "" and "only at home" in got[1] and got[2] == 1, got)
with open(f"{T}/binary", "wb") as f:
    f.write(bytes(range(256)) * 200)
sh(f"pass insert -m work/binary < {T}/binary")
check("one that is no text", sh(f"python3 -B {T}/bin/pass show work/binary | cmp - {T}/binary").stdout == "" and other("gopass show work/binary user")[2] == 1)
for name in ("bank/main", "Bank", "homelab/disk-key", "lend/never", "work/../bank/main", "./bank/main", "bank//main", "bank/./main", "/bank/main", "work/link", "BANK/main",
             "../.password-store/bank/main", "-c", "--", "bank/main\n", "bank/main.gpg", "", "bank", "homelab", "./" * 40 + "bank/main"):
    said, content = asks(name)
    check(f"kept: {name!r}", not content and "no" in said and "main" not in said["no"], said, content)
check("a new one", other("pass insert -m work/new", "fresh\n")[2] == 0 and sh("pass show work/new").stdout == "fresh\n")
check("never over an old one", "Change it at home" in other("pass insert -m work/token", "bad")[1] and sh("pass show work/token").stdout.startswith("abc"))
check("the first line, without -m", other("pass insert work/first", "one\ntwo\n")[2] == 0 and sh("pass show work/first").stdout == "one\n")
check("gopass takes all of it", other("gopass insert work/all", "one\ntwo\n")[2] == 0 and sh("pass show work/all").stdout == "one\ntwo\n")
for name in (".git/refs/heads/x", ".git/config", "work/.hidden", ".gpg-id", ".extensions/x", "work/../.git/x", "work/" + "x" * 200):
    said, _ = asks(name, "insert", b"bad\n")
    check(f"no entry of that name: {name[:30]!r}", "no" in said, said)
check("and nothing was made of them", not [x for x in sh(f"find {T}/.password-store -name '.*'").stdout.split("\n")[1:] if x and not x.endswith("/.gpg-id")], sh(f"find {T}/.password-store -name '.*'").stdout)
got = sh(f"head -c {(1 << 20) + 9} /dev/zero | python3 -B {T}/bin/pass insert -m work/large")
check("too large for an entry: said there", got.returncode == 1 and "too large" in got.stderr, got)
said = asks("work/large", "insert", b"x" * ((1 << 20) + 9))[0], asks("work/cut", "insert", b"half of", bytes=100)[0]
check("and here, and so is one that was cut off", "no" in said[0] and "as a whole" in said[1]["no"] and not any(os.path.exists(f"{T}/.password-store/work/{x}.gpg") for x in ("large", "cut")), said)
answers = []
both = [threading.Thread(target=lambda i=i: answers.append((i, asks("work/race", "insert", f"{i}\n".encode())[0]))) for i in range(4)]
[x.start() for x in both], [x.join() for x in both]
won = [i for i, said in answers if "ok" in said]
check("the same new one from several at once: the first stays", len(won) == 1 and sh("pass show work/race").stdout == f"{won[0]}\n", answers)
check("not into what stays", other("pass insert -m bank/new", "bad")[2] == 1 and not os.path.exists(f"{T}/.password-store/bank/new.gpg"))
for junk in (b"\n", b"{}\n", b"[]\n", b'{"do": "show", "name": 5}\n', b'{"do": "run", "name": "x"}\n', b"x" * 70000 + b"\n", b'{"do": "show", "bytes": -1, "name": "work/token"}\n'):
    s = socket.socket(socket.AF_UNIX)
    s.connect(f"{T}/run/ask.sock")
    try:
        s.sendall(junk)
        s.shutdown(socket.SHUT_WR)
        s.makefile("rb").read()
    except OSError:
        pass
asks("x\n2026-01-01 00:00:00 show forged given")
check("no forged lines in the log", not any(x.startswith("2026-01-01") for x in log().split("\n")))
for name in ("/" * 300 + "work/other", "work/other" + "/" * 300, "./" * 150 + "work/other", "work/" + "/" * 300 + "other", "w\u00f6rk/\ud800"):
    said, content = asks(name)
    check(f"nothing is given without its name in the log: {name[:12]!r}", "no" in said or "show work/other given" in log(), said)
crowd = [socket.socket(socket.AF_UNIX) for _ in range(70)]
[s.connect(f"{T}/run/ask.sock") for s in crowd]
[s.close() for s in crowd]
check("still answers after nonsense, and after a crowd", other("pass show work/token")[0].startswith("abc"))
os.rename(f"{T}/kept/asked.log", f"{T}/kept/log"), os.mkdir(f"{T}/kept/asked.log"), lender.written.clear()
said = [asks("work/binary") for _ in range(2)]
os.rmdir(f"{T}/kept/asked.log"), os.rename(f"{T}/kept/log", f"{T}/kept/asked.log")
check("what can't be written down is not given, however often it is asked for", all("can't write down" in x[0].get("no", "") and not x[1] for x in said), [x[0] for x in said])

# A whole crowd at once: each answer goes out as soon as it is there, and no more than three are worked on at a time.
slow, now, most = lender.store, [], []


def store(*args, **kw):
    now.append(1), most.append(len(now))
    try:
        time.sleep(.2)
        return slow(*args, **kw)
    finally:
        now.pop()


lender.store, start, took = store, time.time(), []
crowd = [threading.Thread(target=lambda: (asks("work/token"), took.append(time.time() - start))) for _ in range(12)]
[x.start() for x in crowd], [x.join() for x in crowd]
lender.store = slow
check("a crowd: three at a time, and nobody waits for the last", max(most) == 3 and min(took) < max(took) / 2, max(most), took)

for i in range(40):
    sh(f"cp {T}/.password-store/work/other.gpg {T}/.password-store/work/n{i}.gpg")
lender.recent.clear()
many = [asks(f"work/n{i}")[0] for i in range(40)]
check("so many an hour, not more", ["ok" in x for x in many] == [True] * 30 + [False] * 10, many)
check("but the same one again", "ok" in asks("work/n0")[0])
again = lend.Lender()
again.serve(f"{T}/run/ask.sock")
check("a new start is no new hour", "ok" in asks("work/n0")[0] and "no" in asks("work/token")[0], asks("work/token"))
lender = again
lender.recent.clear()
check("every question is written down once an hour, no content", log().count("show work/token given") in (1, 2) and "show bank/main no" in log() and "abc" not in log() and "SECRET" not in log(), log())

# Pushing the store: where it always goes, and nothing else.
sh(f"git init -q --bare {T}/remote.git; cd {T}/.password-store && git init -qb main && git add -A && git -c user.name=me -c user.email=me@example.com commit -qm all && git remote add origin {T}/remote.git && git config push.autoSetupRemote true")
got = other("pass git push")
check("a push", got[2] == 0 and sh(f"git -C {T}/remote.git rev-parse main").stdout == sh(f"git -C {T}/.password-store rev-parse main").stdout, got)
sh(f"mv {T}/remote.git {T}/gone.git")
for line in ("pass git push", "gopass sync"):
    got = other(line)
    check(f"one that home can't do is said: {line}", got[2] == 1 and "could not push" in got[1], got)
for line in ("pass git pull", "pass git log", "pass git push --force", "pass git push elsewhere", "pass git config x y", "pass git"):
    got = other(line)
    check(f"its git is at home: {line}", got[2] == 1 and "at home" in got[1], got)

# An answer that was cut off on the way.
half = socket.socket(socket.AF_UNIX)
half.bind(f"{T}/run/half.sock"), half.listen()


def halfway():
    one, _ = half.accept()
    one.recv(9999), one.sendall(b'{"ok": true, "bytes": 100}\nthe first of it'), one.close()


threading.Thread(target=halfway, daemon=True).start()
os.environ["BORROW_FROM"] = f"{T}/run/half.sock"
got = other("pass show work/token")
check("one that was cut off is not passed on", got[0] == "" and "not all of it" in got[1] and got[2] == 1, got)
os.environ["BORROW_FROM"] = f"{T}/run/ask.sock"
sh("gpgconf --kill gpg-agent")
os.rename(f"{T}/gnupg/private-keys-v1.d", f"{T}/gnupg/gone")
check("locked: says so at once", "locked" in other("pass show work/token")[1], other("pass show work/token"))
check("and for a new start", "locked" in str(lend.tend(lend.Lender().never)), lend.tend(lend.Lender().never))


class Other:
    """An other side whose helper for the notes says this."""
    to, options = "me@there", []

    def __init__(self, says):
        self.command = lambda *_: ["bash", "-c", says]


lend.TO, root = "me@there:22", T.replace("/", "-")
for what, says, right in (("a folder of notes that leads to others", f"read x; echo '{root}-work-x/../{root}-personal 1234'; echo .", "not a folder of notes"),
                          ("a line without an end", "read x; head -c 100000000 /dev/zero", "helper is gone"),
                          ("lines without an end", f"read x; while echo '{root}-work-'$((i++)); do :; done", "helper is gone"),
                          ("a flood of errors", "read x; head -c 30000000 /dev/zero >&2; echo that was it >&2", "that was it")):
    said = lend.tend(lambda: lend.NotesThere(Other(says)).sync({}))
    check(what, right in str(said) and not os.path.exists(f"{T}/.claude"), str(said)[:300])
timer, threading.Timer = threading.Timer, lambda _, do: timer(1, do)
start, said = time.time(), lend.tend(lambda: lend.NotesThere(Other("read x; sleep 60")).sync({}))
threading.Timer = timer
check("one that says nothing", "helper is gone" in str(said) and time.time() - start < 20, said)
said = lend.tend(lambda: lend.NotesThere(Other(f"read x; printf '! x: \\033[2J not this one\\n.\\n'")).sync({}))
check("what is wrong there is told here, and nothing more than told", len(said) == 1 and "\x1b" in said[0] and "\x1b" not in lend.plain(said[0]) and "?[2J not this one" in lend.plain(said[0]), said)

# What `lend status` prints is only ever text.
lend.write_status(up=True, since=time.time(), wrong=["there: \x1b]0;x\x07 a"], spare=["\x1b[2Jb"], trouble="\x9bc")
import io
with contextlib.redirect_stdout(io.StringIO()) as shown:
    lend.status()
check("its words can't write on my screen", not any(ord(c) < 32 and c != "\n" or ord(c) > 126 for c in shown.getvalue()) and "NOT there" in shown.getvalue(), shown.getvalue())
os.environ["BORROW_FROM"] = f"{T}/run/none.sock"
check("no connection: says so", "not connected" in other("pass show work/token")[1])
sh("gpgconf --kill gpg-agent")
shutil.rmtree(T, ignore_errors=True)
sys.exit(f"{len(bad)} bad: {bad}" if bad else print("all right"))
