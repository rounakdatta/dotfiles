"""python3 test_lend.py: passwords lent from a throwaway store, honestly and dishonestly asked for."""
import json, os, shutil, socket, subprocess, sys, tempfile, time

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
for name in ("bank/main", "Bank", "homelab/disk-key", "lend/never", "work/../bank/main", "./bank/main", "bank//main", "bank/./main", "/bank/main", "work/link", "BANK/main",
             "../.password-store/bank/main", "-c", "--", "bank/main\n", "bank/main.gpg", "", "bank", "homelab"):
    s = socket.socket(socket.AF_UNIX)
    s.connect(f"{T}/run/ask.sock")
    s.sendall(json.dumps({"do": "show", "name": name}).encode() + b"\n")
    said = s.makefile("rb").read()
    check(f"kept: {name!r}", b"SECRET" not in said and b'"no"' in said and b"main" not in said, said)
check("a new one", other("pass insert -m work/new", "fresh\n")[2] == 0 and sh("pass show work/new").stdout == "fresh\n")
check("never over an old one", "Change it at home" in other("pass insert -m work/token", "bad")[1] and sh("pass show work/token").stdout.startswith("abc"))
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
s = socket.socket(socket.AF_UNIX)
s.connect(f"{T}/run/ask.sock")
s.sendall(json.dumps({"do": "show", "name": "x\n2026-01-01 00:00:00 show forged given"}).encode() + b"\n")
s.makefile("rb").read()
check("no forged lines in the log", not any(x.startswith("2026-01-01") for x in open(f"{T}/kept/asked.log")))
crowd = [socket.socket(socket.AF_UNIX) for _ in range(70)]
[s.connect(f"{T}/run/ask.sock") for s in crowd]
[s.close() for s in crowd]
check("still answers after nonsense, and after a crowd", other("pass show work/token")[0].startswith("abc"))
for i in range(40):
    sh(f"cp {T}/.password-store/work/other.gpg {T}/.password-store/work/n{i}.gpg")
many = [other(f"pass show work/n{i}")[2] for i in range(40)]
check("so many an hour, not more", 20 < many.count(0) <= 30 and many[-1] == 1, many.count(0))
check("but the same one again", other("pass show work/token")[2] == 0)
log = open(f"{T}/kept/asked.log").read()
check("every question is written down once, no content", log.count("show work/token given") == 1 and "show bank/main no" in log and "abc" not in log and "SECRET" not in log)
sh("gpgconf --kill gpg-agent")
os.rename(f"{T}/gnupg/private-keys-v1.d", f"{T}/gnupg/gone")
check("locked: says so at once", "locked" in other("pass show work/token")[1], other("pass show work/token"))


class Dishonest:
    """An other side whose folder of notes on work leads to one that is not."""
    to, options = "me@there", []
    command = lambda self, *_: ["sh", "-c", f"read x; echo '{T.replace('/', '-')}-work-x/../{T.replace('/', '-')}-personal 1234'; echo ."]


lend.TO = "me@there:22"
try:
    said = lend.NotesThere(Dishonest()).sync({})
except ConnectionError as e:
    said = str(e)
check("a folder of notes that leads to others", "not a folder of notes" in str(said) and not os.path.exists(f"{T}/.claude"), said)
os.environ["BORROW_FROM"] = f"{T}/run/none.sock"
check("no connection: says so", "not connected" in other("pass show work/token")[1])
sh("gpgconf --kill gpg-agent")
shutil.rmtree(T, ignore_errors=True)
sys.exit(f"{len(bad)} bad: {bad}" if bad else print("all right"))
