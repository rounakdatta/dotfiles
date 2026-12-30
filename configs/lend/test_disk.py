"""python3 test_disk.py: when home sends the key of the other computer's disk, and when it doesn't."""
import http.server, json, os, re, subprocess, sys, tempfile, threading, time, urllib.parse

T = tempfile.mkdtemp()
os.makedirs(f"{T}/bin")
KEY = "THE-KEY"
ENTRIES = {"lend/disk": f"{KEY}\nto: root@192.0.2.1:22\nhost key: ssh-ed25519 AAAA\nmachine: 7007 9009\nsince: 1\nevents: lend/events\n", "lend/events": "TOKEN\n"}
EVENTS, SAW = [], []
STATE = f"{T}/state"

# The other computer: says how it stands, and keeps what it was sent.
with open(f"{T}/bin/ssh", "w") as f:
    f.write(f'''#!/usr/bin/env bash
state=$(cat {STATE})
[ "$state" = off ] && {{ echo "Connection timed out" >&2; exit 255; }}
sent=$(cat)
printf '%s' "$sent" >> {T}/sent
[ "${{*: -1}}" = open ] && [ "$sent" = {KEY} ] && echo open > {STATE}
cat {STATE}
''')
os.chmod(f"{T}/bin/ssh", 0o755)
os.environ["PATH"] = f"{T}/bin:{os.environ['PATH']}"


class Log(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        want = json.loads(self.headers["X-Filter"])
        SAW.append(want)
        ok = self.headers["Authorization"] == "Bearer TOKEN"
        found = [e for e in reversed(EVENTS) if e["id"] > want["id"]["+gt"]]
        page, size = int(q["page"][0]), 2  # (few on a page, so that there are several)
        body = json.dumps({"data": found[(page - 1) * size:page * size], "pages": max(1, -(-len(found) // size))} if ok else {"errors": []}).encode()
        self.send_response(200 if ok else 401)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Log)
threading.Thread(target=server.serve_forever, daemon=True).start()
os.environ["LEND_EVENTS"] = f"http://127.0.0.1:{server.server_port}/events"
sys.dont_write_bytecode = True
import disk


def store(what, name):
    body = ENTRIES.get(name)
    return subprocess.CompletedProcess([], 0 if body else 1, (body or "").encode(), b"")


d = disk.Disk("lend/disk", store, T, T)
bad = []


def event(who, what, *things, at=None):
    """An event is about one thing, or about a second one too."""
    first, second = [*(things or (("linode", 7007),)), None][:2]
    thing = lambda x: x and {"type": x[0], "id": x[1], "url": f"/v4/{x[0]}/{x[1]}"}
    EVENTS.append({"id": len(EVENTS) + 1, "username": who, "action": what, "created": at or f"2026-12-29T00:00:{len(EVENTS):02}", "entity": thing(first), "secondary_entity": thing(second)})


def tries(*mine):
    """(how it stands, was the key sent)"""
    open(f"{T}/sent", "w").close()
    try:
        said = d.open(*mine) + d.others()
    except disk.Closed as e:
        said = f"CLOSED {e}{d.others()}"
    with open(f"{T}/sent") as f:
        return said, KEY in f.read()


def check(what, right, *saw):
    print("ok  " if right else "BAD ", what, "" if right else saw)
    right or bad.append(what)


def shown():
    """The number that comes with the list."""
    return int((re.search(r"--it-was-me (\d+)$", d.others()) or [0, 0])[1])


def locked(state="locked"):
    with open(STATE, "w") as f:
        f.write(state + "\n")


locked()
event("me", "linode_create"), event("me", "linode_boot"), event("Linode", "lassie_reboot")
check("it has never looked: the monitoring hears of it", d.unsure() == 1)
said, sent = tries()
check("the first time I am asked, about the very first event too", "me: linode_create" in said and "me: linode_boot" in said and "Linode:" not in said and not sent, said, sent)
check("it was me", tries(shown()) == ("open", True))
check("open already: nothing is sent", tries() == ("open", False))
locked()
check("nothing in the log", tries() == ("open", True))
locked(), event("Linode", "lassie_reboot"), event("Linode", "host_reboot"), event("Linode", "linode_migrate")
check("only the provider's own", tries() == ("open", True))
locked("off")
said, sent = tries()
check("not there at all", "no answer (Connection timed out)" == said and not sent, said)
locked(), event("other", "linode_rescue"), event("Linode", "lassie_reboot"), event("Linode", "lassie_reboot")
for i in (1, 2):
    said, sent = tries()
    check(f"somebody else, asked for the {i}. time", said.count("other: linode_rescue") == 1 and not sent, said, sent)
check("and the monitoring knows", d.unsure() == 1, d.known())
number = shown()
event("other", "disk_imagize")
said, sent = tries(number)
check("what came after the list was shown is not accepted with it", "linode_rescue" not in said and "disk_imagize" in said and not sent, said, sent)
for wrong in (number, 0, 10 ** 9):
    said, sent = tries(wrong)
    check(f"nor with another number: {wrong}", "nothing was accepted" in said and "disk_imagize" in said and not sent, said, sent)
event("other", "linode_boot")
said, sent = tries()
check("two of them: the number is the newest one's", "disk_imagize" in said and "linode_boot" in said and shown() == len(EVENTS) and not sent, said)
locked("off")
said, sent = tries(shown())
check("accepted while it does not answer", said == "no answer (Connection timed out)" and not sent and d.unsure() == 0, said)
locked(), event("other", "linode_reboot")
said, sent = tries()
check("and what is done after that is asked about", "linode_reboot" in said and not sent, said)
tries(shown()), locked()
event("other", "linode_rescue", ("linode", 17007)), event("other", "volume_attach", ("volume", 5), ("linode", 70071)), event("other", "firewall_update", ("firewall", 9))
check("what they do to other machines", tries() == ("open", True))
locked(), event("other", "tag", ("tag", "of_7007_"))
said, sent = tries()
check("its number inside a word", "other: tag" in said and not sent, said)
tries(shown())
for what, things in {"volume_attach": (("volume", 5), ("linode", 7007)), "interface_update": (("interface", 6), ("linode", 7007)), "firewall_update": (("firewall", 9009),), "ip_moved": (("ip", "192.0.2.1"),)}.items():
    locked(), event("other", what, *things)
    said, sent = tries()
    check(f"what they do beside it: {what}", f"other: {what}" in said and not sent, said)
    tries(shown())
locked(), event("other", "linode_rescue")
tries()
del EVENTS[:]
EVENTS.append({"id": 99, "username": "Linode", "action": "lassie_reboot", "created": "2027-04-01T00:00:00"})
said, sent = tries()
check("still, when the log has forgotten it", "other: linode_rescue" in said and not sent, said)
check("until I say so", tries(shown()) == ("open", True))
EVENTS.append({"id": 100, "username": "me", "action": "linode_update", "created": "2027-04-02T00:00:00", "entity": {"type": "linode", "id": 7007}})
check("seen while it is open", d.look() == [[100, "2027-04-02 00:00:00 me: linode_update"]], d.known())
check("and said to be mine while it is open", tries(shown()) == ("open", False) and d.look() == [])
locked()
check("then it opens by itself again", tries() == ("open", True))
locked()
EVENTS.append({"id": 101, "username": None, "action": "linode_config_update", "created": "2027-04-03T00:00:00", "entity": {"type": "linode", "id": 7007}})
said, sent = tries()
check("an event without a name", "linode_config_update" in said and not sent, said)
tries(shown()), locked()
for name, was in list(ENTRIES.items()):
    ENTRIES[name] = ""
    said, sent = tries()
    check(f"locked passwords ({name})", "festie-unlock" in said and not sent, said)
    ENTRIES[name] = was
ENTRIES["lend/events"] = "OLD\n"
said, sent = tries()
check("a token that has ended", "can't be read (401)" in said and not sent, said)
ENTRIES["lend/events"] = "TOKEN\n"
server.shutdown(), server.server_close()
said, sent = tries()
check("no log to read", "can't be read" in said and not sent, said)
locked("\x1b[2Jopen\nor so")
check("its words can't write on my screen", "\x1b" not in d.ask("status") and "\n" not in d.ask("status"), d.ask("status"))
d.know(looked=time.time() - 90000)
check("nobody could look for a day: the monitoring hears of it", d.unsure() == 1)
with open(d.path, "w") as f:
    f.write('{"read":')
check("a broken memory is none", d.known() == {"read": 0, "others": []})
check("asks only for what is new", SAW[-1]["id"]["+gt"] == 101, SAW[-1])
check("the key is written down nowhere", subprocess.run(["grep", "-rl", KEY, T, "--exclude=sent", "--exclude-dir=bin"], capture_output=True).stdout == b"")
sys.exit(f"{len(bad)} wrong" if bad else print("all right"))
