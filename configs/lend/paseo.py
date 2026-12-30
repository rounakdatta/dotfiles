"""The way from home's Paseo to the one on the other computer, which every click in a chat over there takes.

Paseo knows one way to each computer. The two met over its public relay, where an answer takes ten times as long as through
the door that home comes in by anyway. So home's Paseo goes through that door, with its own `ssh://` to the Host that lend.py
writes down for ssh. While the door stays shut it goes over the relay, so that the chats there can be reached all the same.

`paseo host` holds the address with the password in it; the one on the relay is kept here meanwhile. A new password or a new
machine is told to `paseo host` with its address on the relay, and the rest follows by itself.
"""
import contextlib, json, os, subprocess, time, urllib.parse

HOSTS = os.path.expanduser("~/.paseo/hosts.json")
PASEO = os.path.expanduser("~/.paseo-app/bin/paseo")
PORT = 6767  # where the Paseo there listens, and all that its door leads to (agentfest, flake.nix)
OPEN, SHUT = 4, 12  # rounds that the door has to be open, or shut, before Paseo changes over
PATIENCE = 45  # seconds for Paseo to come through the door


def door(name):
    """What ssh knows the door by. (Not the name itself, which may lead to the machine.)"""
    return f"{name}-door"


class Way:
    def __init__(self, name, kept, config):
        self.name, self.door = name, f"ssh://{door(name)}"
        self.kept, self.config = kept, config  # the files with its address on the relay, and with its Host for ssh
        self.open = self.shut = self.again = 0

    def host(self):
        """What Paseo here has on the other computer."""
        with contextlib.suppress(OSError, ValueError, LookupError, TypeError), open(HOSTS) as f:
            return next((x for x in json.load(f) if x["label"] == self.name and x["enabled"] and x["registrationId"] and x["connection"]), None)

    def relay(self):
        with contextlib.suppress(OSError), open(self.kept) as f:
            return f.read()

    def keep(self, address):
        with open(os.open(f"{self.kept}.new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            f.write(address)
        os.replace(f"{self.kept}.new", self.kept)

    def through(self, relay):
        """Its address through the door, with the password from the one on the relay."""
        password = urllib.parse.parse_qs(urllib.parse.urlsplit(relay).query).get("password", [""])[0]
        return self.door + (f"?password={urllib.parse.quote(password, safe='')}" if password else "")

    def answers(self):
        """Does the Paseo there answer through the door? (A door from before this leads nowhere.)"""
        ask = ["ssh", "-F", self.config, "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-W", f"127.0.0.1:{PORT}", door(self.name)]
        with contextlib.suppress(subprocess.TimeoutExpired):
            return subprocess.run(ask, input=b"GET / HTTP/1.0\r\n\r\n", capture_output=True, timeout=20).stdout.startswith(b"HTTP/")

    def go(self, host, address):
        done = subprocess.run([PASEO, "host", "update", host["registrationId"], "--connection", address, "--json"], stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        if done.returncode:  # (what it says could have the address in it)
            raise ConnectionError(f"`paseo host update` ended with {done.returncode}")

    def arrives(self, address):
        """Paseo writes down that it is there."""
        end = time.time() + PATIENCE
        while time.time() < end:
            if (host := self.host()) and host["connection"] == address and host.get("status") == "online":
                return True
            time.sleep(.5)

    def round(self, up):
        """Once every some seconds: is the door open? Returns which way Paseo takes from now on, if that is another one."""
        self.open, self.shut = (self.open + 1, 0) if up else (0, self.shut + 1)
        if not (host := self.host()):
            return None
        address = host["connection"]
        if address.startswith("relay://"):
            if address != self.relay():
                self.keep(address)
                self.again = 0
            if self.open < OPEN or time.time() < self.again:
                return None
            self.again = time.time() + 300
            if not self.answers():
                return None
            self.go(host, self.through(address))
            if self.arrives(self.through(address)):
                self.again = 0
                return "through the door"
            self.again = time.time() + 86400  # (each time takes the chats there away for as long as that took)
            self.go(host, address)
            return "over the relay, though the door is open: it did not come through. It tries again tomorrow"
        if address.split("?")[0] == self.door and self.shut >= SHUT and (relay := self.relay()):
            self.go(host, relay)
            return "over the relay, for the door is shut"

    def now(self):
        """For `lend status`."""
        address = (self.host() or {}).get("connection", "")
        return "through its door" if address.split("?")[0] == self.door else "over the relay" if address.startswith("relay://") else "as `paseo host` says"
