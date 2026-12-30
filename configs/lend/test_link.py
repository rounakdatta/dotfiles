"""python3 test_link.py: `lend run` over a real connection, to an sshd of its own on this computer, and what can go wrong with it."""
import contextlib, getpass, glob, http.server, io, json, os, resource, shutil, signal, socket, socketserver, subprocess, sys, tempfile, threading, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
T = tempfile.mkdtemp(dir="/tmp")
HOME, THERE = f"{T}/my/home", f"{T}/my-home"  # (a project of the same name in both, as on two computers of mine)
WORK, PERSONAL = (f".claude/projects/{HOME.replace('/', '-')}-{x}/memory" for x in ("work", "personal"))
sys.dont_write_bytecode = True
bad = []


def check(what, right, *saw):
    print("ok  " if right else "BAD ", what, "" if right else saw, flush=True)
    right or bad.append(what)


def soon(what, seconds=90):
    """Until it is so."""
    end = time.time() + seconds
    while time.time() < end:
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            if got := what():
                return got
        time.sleep(.1)
    return False


def write(path, content, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(content)
    os.chmod(path, mode)


def text(path):
    with contextlib.suppress(OSError), open(path) as f:
        return f.read()


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# -- the other computer: an sshd for this user, whose every command runs in a home of its own ------------
DOOR, THEIR_SERVICE, MY_SERVICE, STATUS, THEIR_PASEO = port(), port(), port(), port(), port()
for name in ("host", "key"):
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", f"{T}/{name}"], check=True)
write(f"{T}/bin/over-there", f'''#!/usr/bin/env bash
export HOME={THERE} PATH={T}/bin:$PATH LEND_KEPT={THERE}/.local/share/lend
cd && exec bash -c "$SSH_ORIGINAL_COMMAND"
''', 0o755)
for tool, program in (("lend-notes", "notes.py"), ("lend-spare", "spare.py")):
    write(f"{T}/bin/{tool}", f"#!/usr/bin/env bash\nexec python3 -B {HERE}/{program} \"$@\"\n", 0o755)
write(f"{T}/sshd_config", f'''Port {DOOR}
ListenAddress 127.0.0.1
HostKey {T}/host
AuthorizedKeysFile {T}/key.pub
StrictModes no
PidFile none
PasswordAuthentication no
KbdInteractiveAuthentication no
StreamLocalBindUnlink yes
PermitOpen 127.0.0.1:{THEIR_PASEO}
ClientAliveInterval 2
ClientAliveCountMax 2
MaxSessions 50
SetEnv PATH={os.environ["PATH"]}
ForceCommand {T}/bin/over-there
''')
os.makedirs(f"{THERE}/.cache/lend")


def sshd():
    p = subprocess.Popen([shutil.which("sshd") or "/usr/sbin/sshd", "-D", "-e", "-f", f"{T}/sshd_config"], stderr=open(f"{T}/sshd.log", "a"), start_new_session=True)
    assert soon(lambda: socket.create_connection(("127.0.0.1", DOOR), 1).close() or True), text(f"{T}/sshd.log")
    return p


# -- home: a store of passwords that is only files, a service, and the log of the machine's provider ------
write(f"{T}/home-bin/pass", f'#!/usr/bin/env bash\n[ "$1" = show ] && exec cat "{T}/store/$2"\nexit 1\n', 0o755)
for name, content in {"lend/never": "bank\n", "work/token": "abc\n", "lend/events": "TOKEN\n",
                      "lend/disk": f"KEY\nto: root@127.0.0.1:{port()}\nhost key: ssh-ed25519 AAAA\nmachine: 7007\nsince: 1\nevents: lend/events\n"}.items():
    write(f"{T}/store/{name}", content), write(f"{HOME}/.password-store/{name}.gpg", "")
looked = []


class Provider(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        looked.append(time.time())
        body = json.dumps({"pages": 1, "data": [{"id": 9, "username": "other", "action": "linode_rescue", "created": "2026-12-30T00:00:00", "entity": {"type": "linode", "id": 7007}}]}).encode()
        self.send_response(200), self.send_header("Content-Length", str(len(body))), self.end_headers(), self.wfile.write(body)

    log_message = lambda *_: None


class Service(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.sendall(b"mine")


provider = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Provider)
service = socketserver.ThreadingTCPServer(("127.0.0.1", MY_SERVICE), Service)
plug = socketserver.ThreadingUnixStreamServer(f"{T}/mine.sock", Service)
[threading.Thread(target=x.serve_forever, daemon=True).start() for x in (provider, service, plug)]
write(f"{HOME}/.config/one.json", json.dumps({"every": 1, "disk": "lend/disk"}))
write(f"{HOME}/.config/two.json", json.dumps({"every": 1, "disk": "lend/disk", "anHour": 29}))
os.symlink("one.json", f"{HOME}/.config/lend.json")
os.environ |= {"HOME": HOME, "PATH": f"{T}/home-bin:{os.environ['PATH']}", "LEND_TO": f"{getpass.getuser()}@127.0.0.1:{DOOR}", "LEND_KEY": f"{T}/key", "LEND_HOST_KEY": " ".join(text(f"{T}/host.pub").split()[:2]),
               "LEND_AWAY": f"{THERE}/.cache/lend", "LEND_AWAY_KEPT": f"{THERE}/.local/share/lend", "LEND_SERVICES": f"127.0.0.1:{THEIR_SERVICE}=127.0.0.1:{MY_SERVICE} {THERE}/.cache/lend/theirs.sock={T}/mine.sock", "LEND_STATUS_PORT": str(STATUS),
               "LEND_EVENTS": f"http://127.0.0.1:{provider.server_port}/", "BORROW_FROM": f"{THERE}/.cache/lend/home.sock"}
[os.environ.pop(x, None) for x in ("LEND_RUN", "LEND_KEPT", "LEND_DOOR")]
RUN, KEPT = f"{HOME}/.cache/lend", f"{HOME}/.local/share/lend"
COPY = f"{KEPT}/notes/{WORK.split('/')[2]}/copy"


def run(first="", **env):
    """`lend run`, perhaps with something of it changed first."""
    code = ["-c", f"import sys; sys.path.insert(0, {HERE!r}); import lend, spare; {first}; lend.run()"] if first else [f"{HERE}/lend.py", "run"]
    return subprocess.Popen([sys.executable, "-B", *code], env=os.environ | env, stdout=open(f"{T}/log", "a"), stderr=subprocess.STDOUT)


def status():
    return json.loads(text(f"{KEPT}/status.json") or "{}")


def password():
    r = subprocess.run([sys.executable, "-B", f"{HERE}/borrow.py", "work/token"], capture_output=True, text=True)
    return r.stdout == "abc\n"


def reaches():
    """The two services at home, from over there: one has a port, one a socket."""
    with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", THEIR_SERVICE), 1) as s, socket.socket(socket.AF_UNIX) as u:
        s.settimeout(2), u.settimeout(2), u.connect(f"{THERE}/.cache/lend/theirs.sock")
        return s.recv(9) == u.recv(9) == b"mine"
    return False


def kept(name):
    """A note on work, as the newest commit of home's copy has it."""
    return subprocess.run(["git", "-C", COPY, "show", f"main:{name}"], capture_output=True, text=True).stdout


def end(p):
    p.terminate()
    return p.wait(20)


def log():
    return text(f"{T}/log")[-3000:]


door = sshd()
write(f"{HOME}/{WORK}/from-home.md", "home\n"), write(f"{HOME}/{PERSONAL}/private.md", "mine\n"), write(f"{THERE}/{WORK}/from-there.md", "there\n")
write(f"{THERE}/.claude/projects/-home-rounak-work/chat.jsonl", "{}\n"), write(f"{THERE}/work/loose.txt", "loose\n")
p = run()
check("it connects, and lends passwords and services", soon(lambda: password() and reaches()), log())
check("notes on work go both ways", soon(lambda: text(f"{THERE}/{WORK}/from-home.md") == "home\n" and text(f"{HOME}/{WORK}/from-there.md") == "there\n"), status(), log())
check("the others go there", soon(lambda: text(f"{THERE}/{PERSONAL}/private.md") == "mine\n"), status(), log())
write(f"{THERE}/{PERSONAL}/private.md", "changed there\n"), write(f"{THERE}/{PERSONAL}/new.md", "from there\n"), write(f"{THERE}/{WORK}/last.md", "and this\n")
soon(lambda: text(f"{HOME}/{WORK}/last.md")), time.sleep(2)
check("and nothing of them comes back", text(f"{HOME}/{PERSONAL}/private.md") == "mine\n" and text(f"{HOME}/{PERSONAL}/new.md") is None)
check("the work there is copied", soon(lambda: text(f"{HOME}/.claude/projects/-home-rounak-work/chat.jsonl") and text(f"{KEPT}/from-there/work/loose.txt") == "loose\n"), status(), log())
said = soon(lambda: (x := json.load(urllib.request.urlopen(f"http://127.0.0.1:{STATUS}/", timeout=5)))["others"] == 1 and x["same"] and x["spared"] and x)
check("the monitoring is told", said, status(), log())

# What others did to the machine: `lend open` shows it, and takes a yes for just that.
lend_ = lambda *a: subprocess.run([sys.executable, "-B", f"{HERE}/lend.py", *a], capture_output=True, text=True)
said = lend_("open")
check("`lend open` says what others did, and how to accept it", "2026-12-30 00:00:00 other: linode_rescue" in said.stdout and said.stdout.endswith("lend open --it-was-me 9\n"), said)
said = lend_("status")
check("and so does `lend status`", "other: linode_rescue" in said.stdout and "--it-was-me 9" in said.stdout and said.stdout.startswith("up since"), said)
said = lend_("open", "--it-was-me")
check("it takes no yes without the number", "lend open --it-was-me NUMBER" in said.stderr and json.loads(text(f"{KEPT}/disk.json"))["others"], said)
said = lend_("open", "--it-was-me", "9")
check("accepted", "rescue" not in said.stdout and json.loads(text(f"{KEPT}/disk.json"))["others"] == [], said)
said = lend_("spare")
check("`lend spare` says what is kept", "chats: 1 files" in said.stdout and "loose files: 1 files" in said.stdout, said)

# The other side's helper for the notes breaks: that is said, and the passwords stay.
since = status()["since"]
os.rename(f"{T}/bin/lend-notes", f"{T}/bin/away"), write(f"{T}/bin/lend-notes", "#!/usr/bin/env bash\necho it is broken >&2; exit 1\n", 0o755)
[os.kill(int(x), signal.SIGKILL) for x in subprocess.run(["pgrep", "-f", f"python3 -B {HERE}/notes.py"], capture_output=True, text=True).stdout.split() if f"HOME={THERE}" in (text(f"/proc/{x}/environ") or "")]
check("a helper that is broken is said", soon(lambda: "it is broken" in str(status()["wrong"])), status(), log())
check("and is no reason to hang up", password() and reaches() and status()["since"] == since and p.poll() is None, status(), log())
os.replace(f"{T}/bin/away", f"{T}/bin/lend-notes"), write(f"{HOME}/{WORK}/healed.md", "x\n")
check("until it works again", soon(lambda: text(f"{THERE}/{WORK}/healed.md") and status()["wrong"] == []) and status()["since"] == since, status(), log())

# A copy is damaged, as after a hard reset. (It gets what is missing from the other one, or begins anew: test_notes.py.)
for side, copy in (("here", COPY), ("there", COPY.replace(HOME, THERE))):
    [os.remove(x) for x in glob.glob(f"{copy}/objects/*/*")]
    write(f"{THERE}/{WORK}/after-{side}.md", "x\n"), write(f"{HOME}/{WORK}/too-{side}.md", "x\n")
    healed = soon(lambda: text(f"{HOME}/{WORK}/after-{side}.md") and text(f"{THERE}/{WORK}/too-{side}.md") and kept(f"after-{side}.md") and status()["wrong"] == [])
    names = [{*os.listdir(f"{x}/{WORK}")} for x in (HOME, THERE)]
    check(f"a copy that is damaged {side} is whole again, and so are the notes", healed and names[0] == names[1] >= {"from-home.md", "from-there.md", "healed.md"} and not subprocess.run(["git", "-C", copy, "fsck"], capture_output=True).returncode, names, status(), log())
check("and the passwords stay", password() and status()["since"] == since, status(), log())

# More than notes can be.
folder = f"{THERE}/.claude/projects/{HOME.replace('/', '-')}-work-huge/memory"
[write(f"{T}/huge/memory/{i}.md", f"{i}" * 500_000) for i in range(10, 90)]
os.rename(f"{T}/huge", folder[:-7])  # (all at once: half of it is not too much)
check("too much for notes stays there", soon(lambda: "too much for notes" in str(status()["wrong"])) and not os.path.exists(f"{folder.replace(THERE, HOME)}/10.md") and password(), status(), log())
huge = [f"{x}/{folder.split('/')[-2]}" for x in (f"{THERE}/.claude/projects", f"{THERE}/.local/share/lend/notes", f"{HOME}/.claude/projects", f"{KEPT}/notes")]
soon(lambda: [shutil.rmtree(x, ignore_errors=True) for x in huge] and not any(map(os.path.exists, huge)))  # (somebody may be at work in one)

# Both programs die at once, as when the pod is killed.
master = subprocess.run(["pgrep", "-f", f"^ssh -N -M .*{RUN}/connection"], capture_output=True, text=True).stdout.split()
p.kill(), [os.kill(int(x), signal.SIGKILL) for x in master], p.wait()
check("a hard kill leaves its socket", master and os.path.exists(f"{RUN}/connection"), master)
said = lend_("status")
check("`lend status` says that nothing runs, whatever was last", said.stdout.startswith("NOT running") and "\nup since" in said.stdout, said)
write(f"{RUN}/files/lent-1/half-a-file", "x")
p = run()
check("and the next one connects all the same", soon(lambda: password() and reaches()), log())
check("without what passed through the last one", os.listdir(f"{RUN}/files") == [], os.listdir(f"{RUN}/files"))

# The connection goes: home goes on by itself, and still reads the provider's log.
os.killpg(door.pid, signal.SIGKILL), door.wait()
[os.kill(int(x), signal.SIGKILL) for x in subprocess.run(["pgrep", "-f", f"^ssh -N -M .*{RUN}/connection"], capture_output=True, text=True).stdout.split()]
check("it is lost, and says so", soon(lambda: status()["up"] is False and status()["trouble"]), status(), log())
write(f"{HOME}/{WORK}/meanwhile.md", "written meanwhile\n")
check("home's own copies go on", soon(lambda: kept("meanwhile.md")), status(), log())
end(p), looked.clear(), shutil.rmtree(f"{KEPT}/from-there")
os.remove(f"{KEPT}/disk.json")
p = run()
check("the provider's log is read though nobody answers", soon(lambda: looked and json.loads(text(f"{KEPT}/disk.json"))["others"]) and "no answer" in soon(lambda: status()["disk"]), status(), log())
door = sshd()
check("and it is back when they are", soon(lambda: password() and reaches() and text(f"{THERE}/{WORK}/meanwhile.md")), status(), log())
end(p)

# A connection that hangs still holds a port.
stuck = subprocess.Popen(["ssh", "-N", "-F", "none", "-p", str(DOOR), "-i", f"{T}/key", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR",
                          "-R", f"127.0.0.1:{THEIR_SERVICE}:127.0.0.1:1", f"{getpass.getuser()}@127.0.0.1"])
assert soon(lambda: socket.create_connection(("127.0.0.1", THEIR_SERVICE), 1).close() or True)
p = run()
check("a port that something holds is named, and the rest is lent", soon(lambda: password() and f"127.0.0.1:{THEIR_SERVICE} is not lent yet" in status()["trouble"]), status(), log())
stuck.send_signal(signal.SIGSTOP)
check("it is lent as soon as that is gone", soon(reaches) and soon(lambda: status()["trouble"] == ""), status(), log())
stuck.kill(), stuck.wait()

# Another version or configuration of it.
os.remove(f"{HOME}/.config/lend.json"), os.symlink("two.json", f"{HOME}/.config/lend.json")
try:
    code = p.wait(20)
except subprocess.TimeoutExpired:
    code = "still there", p.kill()
check("it ends by itself when it is out of date", code == 0, code, log())

# No name service, and a disk that is nearly full.
p, began = run(LEND_DOOR="nowhere.invalid"), time.time()
check("without a name service it goes on", soon(lambda: "gaierror" in status()["trouble"]) and p.poll() is None, status(), log())
write(f"{HOME}/{WORK}/no-names.md", "x\n")
check("and home's own copies too", soon(lambda: kept("no-names.md")), status(), log())
end(p)
p = run("spare.room = lambda size=0: False")
soon(password), time.sleep(1)
write(f"{HOME}/{WORK}/full.md", "x\n"), write(f"{THERE}/{WORK}/not-now.md", "x\n")
check("with a full disk home's own copies go on", soon(lambda: kept("full.md")), status(), log())
time.sleep(3)
check("and nothing comes in", text(f"{HOME}/{WORK}/not-now.md") is None and p.poll() is None)
check("it hangs up in good order", end(p) == 0 and not os.path.exists(f"{RUN}/connection"), log())

# The disk is so full that not even the status can be written: the copy of the work, once an hour, is not made all the time.
write(f"{T}/bin/lend-spare", f"#!/usr/bin/env bash\necho x >> {T}/runs\nexec python3 -B {HERE}/spare.py\n", 0o755)
write(f"{KEPT}/status.json", json.dumps(status() | {"spared": 1})), os.symlink("/dev/full", f"{KEPT}/status.json.new")
p = run()
soon(lambda: text(f"{T}/runs")), time.sleep(8)
check("a status that can't be written: one copy an hour all the same", text(f"{T}/runs") == "x\n" and status()["spared"] == 1, text(f"{T}/runs"), status(), log())
end(p), os.remove(f"{KEPT}/status.json.new")
check("nothing went wrong unseen", "Traceback" not in text(f"{T}/log"), log())

# -- another machine in the place of that one --------------------------------------------------------------
write(f"{T}/bin/lend-spare", f"#!/usr/bin/env bash\nexec python3 -B {HERE}/spare.py \"$@\"\n", 0o755)


def gone():
    """That machine is switched off."""
    os.killpg(door.pid, signal.SIGKILL), door.wait()
    [os.kill(int(x), signal.SIGKILL) for x in subprocess.run(["pgrep", "-f", f"^ssh -N -M .*{RUN}/connection"], capture_output=True, text=True).stdout.split()]
    soon(lambda: status()["up"] is False)


write(f"{THERE}/.codex/auth.json", "signed in\n"), write(f"{THERE}/.paseo/server-id", "srv_1"), write(f"{THERE}/.paseo/agents/x/1.json", "a chat"), write(f"{THERE}/.ssh/id", "its own")
p = run()
check("what it is signed in to is kept here", soon(lambda: text(f"{KEPT}/moving/.codex/auth.json") == "signed in\n" and status()["moving"]), status(), log())
check("and it is given nothing", status().get("back", "") == "" and not os.path.exists(f"{KEPT}/from-there/owed"), status())
write(f"{THERE}/work/last.txt", "the last\n"), write(f"{THERE}/.codex/auth.json", "signed in again\n")
said = lend_("now")
check("`lend now` brings what changed, and waits for it", said.returncode == 0 and "is here" in said.stdout and text(f"{KEPT}/from-there/work/last.txt") == "the last\n" and text(f"{KEPT}/moving/.codex/auth.json") == "signed in again\n", said, status(), log())
gone(), os.rename(THERE, f"{T}/gone"), os.makedirs(f"{THERE}/.cache/lend")
said = lend_("now")
check("and says when it can't", said.returncode == 1 and "NOT all of it" in said.stderr, said)
door = sshd()
check("a new one there is signed in like the last one", soon(lambda: text(f"{THERE}/.codex/auth.json") == "signed in again\n" and text(f"{THERE}/.paseo/agents/x/1.json") == "a chat"), status(), log())
check("its work and what was said come back too", soon(lambda: text(f"{THERE}/work/loose.txt") == "loose\n" and text(f"{THERE}/.claude/projects/-home-rounak-work/chat.jsonl") == "{}\n"), status(), log())
check("and it says when that is done", soon(lambda: "its work is there again: all of it" in status()["back"]) and "its work is there again" in subprocess.run([sys.executable, "-B", f"{HERE}/lend.py", "status"], capture_output=True, text=True).stdout, status(), log())
check("but not what isn't meant to move", not os.path.exists(f"{THERE}/.ssh"))
check("notes and passwords go on as before", soon(lambda: password() and text(f"{THERE}/{WORK}/from-home.md") == "home\n"), status(), log())
first, DOOR = DOOR, port()  # (and one more, at another address: only the entry of its disk says so)
write(f"{T}/sshd_config", text(f"{T}/sshd_config").replace(f"Port {first}", f"Port {DOOR}"))
gone()
door = sshd()
write(f"{T}/store/lend/disk", text(f"{T}/store/lend/disk") + f"door: {getpass.getuser()}@127.0.0.1:{DOOR}\n")
check("it is found at its new address, and home did not start again", soon(lambda: password() and reaches() and status()["up"]) and p.poll() is None, status(), log())
os.rename(f"{T}/store/lend/disk", f"{T}/store/locked")
gone()
door = sshd()
check("and there again while the passwords are locked", soon(lambda: reaches() and status()["up"]), status(), log())
os.rename(f"{T}/store/locked", f"{T}/store/lend/disk")
check("it ends in good order", end(p) == 0 and "Traceback" not in text(f"{T}/log"), log())
os.environ["LEND_TO"] = f"{getpass.getuser()}@127.0.0.1:{DOOR}"

# -- Paseo here goes through the door as well ---------------------------------------------------------------
RELAY = "relay://relay.example:443/srv_1?key=AAAA&password=a%2Bb"


class Theirs(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(403), self.end_headers()

    log_message = lambda *_: None


theirs = http.server.ThreadingHTTPServer(("127.0.0.1", THEIR_PASEO), Theirs)
threading.Thread(target=theirs.serve_forever, daemon=True).start()
write(f"{HOME}/.paseo/hosts.json", json.dumps([{"registrationId": "hst_1", "label": "there", "enabled": True, "status": "online", "connection": RELAY}]))
write(f"{HOME}/.paseo-app/bin/paseo", f'''#!{sys.executable}
import json, os, sys
f = "{HOME}/.paseo/hosts.json"
hosts = json.load(open(f))
hosts[0]["connection"] = sys.argv[5]
json.dump(hosts, open(f + ".new", "w")), os.replace(f + ".new", f)
''', 0o755)
write(f"{HOME}/.config/two.json", json.dumps({"every": 1, "disk": "lend/disk", "paseo": "there"}))
address = lambda: json.loads(text(f"{HOME}/.paseo/hosts.json"))[0]["connection"]
through = lambda to: subprocess.run(["ssh", "-F", f"{RUN}/ssh_config", "-o", "BatchMode=yes", "-W", to, "there-door"], input=b"GET / HTTP/1.0\r\n\r\n", capture_output=True, timeout=20)
p = run(f"import paseo; paseo.PORT, paseo.SHUT = {THEIR_PASEO}, 5")
check("Paseo goes through the door once it stays open", soon(lambda: address() == "ssh://there-door?password=a%2Bb"), address(), status(), log())
check("ssh finds it by that name", through(f"127.0.0.1:{THEIR_PASEO}").stdout.startswith(b"HTTP/"), text(f"{RUN}/ssh_config"), through(f"127.0.0.1:{THEIR_PASEO}"))
check("and it leads to nothing else there", b"prohibited" in (said := through(f"127.0.0.1:{MY_SERVICE}")).stderr and not said.stdout, said)
check("`lend status` says so", "Paseo gets there through its door" in lend_("status").stdout, lend_("status"))
gone()
check("over the relay while it is shut", soon(lambda: address() == RELAY), address(), status(), log())
door = sshd()
check("and through it again", soon(lambda: address().startswith("ssh://there-door")) and "Paseo: through the door" in text(f"{T}/log"), address(), status(), log())
check("the rest is lent as before", soon(lambda: password() and reaches()), status(), log())
check("it ends in good order with that too", end(p) == 0 and "Traceback" not in text(f"{T}/log"), log())
theirs.shutdown()

# -- files and commands over it ---------------------------------------------------------------------------
sys.path.insert(0, HERE)
import far, lend

c = lend.Connection()
check("a connection of its own", c.open(), c.trouble)
write(f"{T}/a file", "one"), write(f"{T}/another", "two")
name = "it's $(touch no) \"re;port\" ä.csv"
places = [c.send(f"{T}/{x}", f"{THERE}/Down loads/{name}", free=True) for x in ("a file", "another")]
check("a file under a name that nothing has", places == [f"{THERE}/Down loads/{name}", f"{THERE}/Down loads/{name[:-4]} (1).csv"] and [text(x) for x in places] == ["one", "two"], places)
check("or in that place", c.send(f"{T}/another", f"{THERE}/Down loads/{name}") == places[0] and text(places[0]) == "two" and len(os.listdir(f"{THERE}/Down loads")) == 2)
c.bring(places[0], f"{T}/back")
with open(f"{T}/large", "wb") as f:
    f.truncate(2 << 30)
check("and back", text(f"{T}/back") == "two")


def fails(kind, *a, **kw):
    try:
        return a[0](*a[1:], **kw)
    except kind as e:
        return f"{type(e).__name__}: {e}"


check("one that isn't there", "ValueError" in str(said := fails(Exception, c.bring, f"{THERE}/none", f"{T}/none")) and "No such file" in said, said)
check("one that is too large", "too large" in str(said := fails(ConnectionError, c.bring, places[0], f"{T}/none", most=2)), said)
before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
said = fails(ValueError, c.receive, "head -c 200000000 /dev/zero | tr '\\0' x >&2; echo the reason >&2; exit 3", io.BytesIO(), 100)
check("a flood of errors fills nothing here", "the reason" in str(said) and resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before < 50_000, said[-50:], resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before)
out = io.BytesIO()
check("nor one of answers", c.receive("yes", out, 100) == 100 == len(out.getvalue()))
start = time.time()
said = fails(ValueError, c.receive, "echo a; sleep 30", io.BytesIO(), 100, 1)
check("one that takes too long is its own fault", "not done after 1 s" in str(said) and time.time() - start < 10 and c.up(), said)
cut = threading.Thread(target=lambda: (soon(lambda: [x for x in os.listdir(f"{THERE}/cut") if os.path.getsize(f"{THERE}/cut/{x}")]), c.p.kill()))
cut.start()
said = fails(Exception, c.send, f"{T}/large", f"{THERE}/cut/large", free=True)
check("a file that was cut off leaves nothing there", said and soon(lambda: os.listdir(f"{THERE}/cut") == [], 10), said, os.listdir(f"{THERE}/cut"))
cut.join(), c.p.wait(), os.killpg(door.pid, signal.SIGKILL)
check("without a connection it says that", "ConnectionError" in str(said := fails(ConnectionError, c.receive, "true", io.BytesIO(), 100)), said)
check("no trace of a run that ended", not subprocess.run(["pgrep", "-f", T], capture_output=True, text=True).stdout.strip(), subprocess.run(["pgrep", "-af", T], capture_output=True, text=True).stdout[:500])

shutil.rmtree(T, ignore_errors=True)
sys.exit(f"{len(bad)} bad: {bad}" if bad else print("all right"))
