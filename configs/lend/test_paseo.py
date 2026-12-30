"""python3 test_paseo.py: the way that home's Paseo takes to the other one, with doors that open and shut."""
import json, os, shutil, stat, sys, tempfile, time

T = tempfile.mkdtemp()
os.environ["HOME"] = T
os.environ["PATH"] = f"{T}/bin:{os.environ['PATH']}"
sys.dont_write_bytecode = True
import paseo

bad = []
SECRET = "a+b/% c&d"  # (with all that an address has to write in another way)
relay = lambda password="a%2Bb%2F%25%20c%26d": f"relay://relay.example:443/srv_1?key=AAAA%2B%2F%3D&ssl=true&password={password}"


def check(what, right, *seen):
    print("ok  " if right else "BAD ", what, "" if right else seen, flush=True)
    right or bad.append(what)


def write(path, content, mode=0o644):
    os.makedirs(os.path.dirname(f"{T}/{path}"), exist_ok=True)
    with open(f"{T}/{path}", "w") as f:
        f.write(content if isinstance(content, str) else json.dumps(content))
    os.chmod(f"{T}/{path}", mode)


def text(path):
    with open(f"{T}/{path}") as f:
        return f.read()


def host(address=None, **more):
    """What Paseo has of the other computer, changed first if there is anything to change."""
    if address or more:
        write(".paseo/hosts.json", [{"registrationId": "hst_0", "label": "another", "enabled": True, "status": "online", "connection": "relay://other"},
                                    {"registrationId": "hst_1", "label": "work", "enabled": True, "status": "online", "connection": address or relay()} | more])
    return json.loads(text(".paseo/hosts.json"))[1]


# Paseo: it writes down the new address at once, and that it is there if the file `arrives` allows that kind of address.
write(".paseo-app/bin/paseo", f"""#!{sys.executable}
import json, os, sys
_, group, what, number, flag, address, *_ = sys.argv
assert (group, what, flag) == ("host", "update", "--connection")
with open("{T}/calls", "a") as f:
    f.write(address + "\\n")
if os.path.exists("{T}/broken"):
    sys.exit("no: " + address)
hosts = json.load(open("{T}/.paseo/hosts.json"))
row = next(x for x in hosts if x["registrationId"] == number)
row |= {{"connection": address, "status": "online" if address.split(":")[0] in open("{T}/arrives").read() else "connecting"}}
json.dump(hosts, open("{T}/.paseo/hosts.new", "w")), os.replace("{T}/.paseo/hosts.new", "{T}/.paseo/hosts.json")
""", 0o755)
# ssh: the door leads to the Paseo there if the file `leads` is there.
write("bin/ssh", f"""#!/bin/sh
echo "$@" >> {T}/asked
cat > /dev/null
[ ! -e {T}/leads ] || printf 'HTTP/1.1 403 Forbidden\\r\\n\\r\\n'
""", 0o755)
write("calls", ""), write("asked", ""), write("arrives", "ssh relay"), write("leads", ""), write("ssh_config", "")
paseo.PATIENCE = 2
way = paseo.Way("work", f"{T}/kept", f"{T}/ssh_config")
rounds = lambda n, up: [x for x in (way.round(up) for _ in range(n)) if x]
calls = lambda: [write("calls", ""), x][1] if (x := text("calls").split("\n")[:-1]) else []

host(relay())
check("a door that opened a moment ago is not taken yet", rounds(paseo.OPEN - 1, True) == [] and calls() == [])
check("one that stays open is", rounds(1, True) == ["through the door"] and host()["connection"] == "ssh://work-door?password=a%2Bb%2F%25%20c%26d", host())
check("with the password as it was", __import__("urllib.parse").parse.unquote(host()["connection"].split("password=")[1]) == SECRET)
check("it asked first, in the way in which Paseo comes", f"-F {T}/ssh_config" in text("asked") and "-W 127.0.0.1:6767 work-door" in text("asked"), text("asked"))
check("the address on the relay is kept, for nobody else to read", text("kept") == relay() and stat.S_IMODE(os.stat(f"{T}/kept").st_mode) == 0o600)
check("`lend status` can say so", way.now() == "through its door", way.now())
check("and that was all", calls() == [host()["connection"]] and rounds(40, True) == [] and calls() == [])
check("the other hosts stay as they are", json.loads(text(".paseo/hosts.json"))[0]["connection"] == "relay://other")

check("a door that is shut for a moment changes nothing", rounds(paseo.SHUT - 1, False) == [] and rounds(2, True) == [] and rounds(paseo.SHUT - 1, False) == [] and calls() == [])
check("one that stays shut does: over the relay, as before", "over the relay" in str(rounds(1, False)) and host()["connection"] == relay() and calls() == [relay()], host())
check("and `lend status` says that", way.now() == "over the relay", way.now())
check("nothing more while it is shut", rounds(40, False) == [] and calls() == [])
check("through the door again once it is open", rounds(paseo.OPEN, True) == ["through the door"] and calls() == ["ssh://work-door?password=a%2Bb%2F%25%20c%26d"])

way = paseo.Way("work", f"{T}/kept", f"{T}/ssh_config")
check("after a start it knows the way back", rounds(paseo.SHUT, False) and host()["connection"] == relay() and calls())
os.remove(f"{T}/leads"), write("asked", "")
check("a door from before this leads nowhere: Paseo is not sent there", rounds(40, True) == [] and calls() == [] and way.now() == "over the relay")
check("and it isn't asked all the time", text("asked").count("\n") == 1, text("asked"))
way.again = 0
write("leads", ""), write("arrives", "relay")
said = rounds(1, True)
check("it is open, and Paseo does not get through: over the relay again", "did not come through" in str(said) and host()["connection"] == relay() and [x.split(":")[0] for x in calls()] == ["ssh", "relay"], said)
check("and that isn't tried all the time, for each time takes the chats away", rounds(40, True) == [] and calls() == [])
write("arrives", "ssh relay")
host(relay("new"))
check("a new password is taken at once", rounds(1, True) == ["through the door"] and host()["connection"] == "ssh://work-door?password=new" and text("kept") == relay("new"), host())
calls()
host("relay://relay.example:443/srv_1?key=AAAA")
check("none at all too", rounds(1, True) == ["through the door"] and host()["connection"] == "ssh://work-door", host())
calls()

write("broken", ""), host(relay("other"))
try:
    said = rounds(1, True)
except ConnectionError as e:
    said = str(e)
check("Paseo does not take it: that is said, without the address", "ended with 1" in said and "other" not in said and "password" not in said and host()["connection"] == relay("other"), said)
os.remove(f"{T}/broken"), calls()

for what, change in {"one that is switched off": {"enabled": False}, "one with another name": {"label": "else"}, "one that somebody gave another address": {"address": "tcp://1.2.3.4:6767?password=x"},
                     "nor one with another door": {"address": "ssh://elsewhere?password=x"}}.items():
    host(**change)
    before = text(".paseo/hosts.json")
    way = paseo.Way("work", f"{T}/kept", f"{T}/ssh_config")
    check(f"{what} is left alone", rounds(20, True) + rounds(20, False) == [] and calls() == [] and text(".paseo/hosts.json") == before)
for what, content in {"no list of hosts": None, "half of one": '[{"label": "wo', "one of another shape": {"hosts": []}}.items():
    os.remove(f"{T}/.paseo/hosts.json") if content is None else write(".paseo/hosts.json", content)
    check(f"{what}: nothing happens", rounds(20, True) + rounds(20, False) == [] and calls() == [] and way.now())

shutil.rmtree(T)
sys.exit(f"{len(bad)} bad: {bad}" if bad else print("all right"))
