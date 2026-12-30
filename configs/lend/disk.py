"""The other computer's encrypted disk: locked after every start, until home sends the key.

Whoever may manage that machine could start it from elsewhere and change its system disk, which is not
encrypted, so that it keeps the key as it comes in. Its provider writes down who did what. So home
sends the key by itself only if nobody but the provider has done anything to the machine since the last
time; if somebody has, even in my name, it stays locked until I say that it was me. `lend open` shows
what was done, and `lend open --it-was-me NUMBER` accepts that list up to its number and nothing later.

The entry (CONFIG["disk"]) has the key, and then:
  to: root@address:port
  host key: ssh-ed25519 …
  machine: its number at the provider, and those of what belongs to it (its firewall)
  since: the number of the first event that can be about it
  events: the entry with a token that may read the provider's log
"""
import contextlib, fcntl, io, json, os, re, time, urllib.request

import far

LOG = os.environ.get("LEND_EVENTS", "https://api.linode.com/v4/account/events")
PROVIDER = "Linode"  # the name it gives itself in its log


class Closed(Exception):
    pass


class Disk:
    def __init__(self, entry, store, kept, run):
        self.entry, self.store, self.run = entry, store, run
        self.path = f"{kept}/disk.json"  # {"read": the newest event we know, "others": [number, words] of each that needs my yes, "looked": when}

    def secret(self, name):
        """The lines of an entry."""
        got = self.store("show", name)
        if got.returncode:
            raise Closed(f"home's passwords are locked, or {name} is gone: run festie-unlock at home")
        return got.stdout.decode().rstrip("\n").split("\n")

    def facts(self):
        key, *rest = self.secret(self.entry)
        return key, dict(x.split(": ", 1) for x in rest if ": " in x)

    def known(self):
        try:
            with open(self.path) as f:
                return json.load(f)
        except (FileNotFoundError, ValueError):  # (then all of it is asked about again)
            return {"read": 0, "others": []}

    def know(self, **what):
        with open(f"{self.path}.new", "w") as f:
            json.dump(self.known() | what, f)
        os.replace(f"{self.path}.new", self.path)

    @contextlib.contextmanager
    def alone(self):
        """`lend run` and `lend open` may both be at it."""
        with open(f"{self.path}.lock", "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            yield

    def look(self):
        """What others did to the machine and I have not said yes to. (The provider forgets after 90 days; this doesn't.)"""
        _, facts = self.facts()
        token = self.secret(facts["events"])[0]
        # (The provider can't be asked for all that is about one machine: in a volume attached to it, or an address moved, it comes second.)
        its = re.compile(r"(?<!\d)(%s)(?!\d)" % "|".join(map(re.escape, [*facts["machine"].split(), facts["to"].split("@")[-1].rsplit(":", 1)[0]])))
        with self.alone():
            known, new, page, pages = self.known(), {}, 1, 1
            read = max(known["read"], int(facts.get("since", 1)) - 1)
            while page <= pages:
                ask = urllib.request.Request(f"{LOG}?page_size=500&page={page}", headers={"Authorization": f"Bearer {token}", "X-Filter": json.dumps({"id": {"+gt": read}})})
                try:
                    with urllib.request.urlopen(ask, timeout=30) as f:
                        got = json.load(f)
                except (OSError, ValueError) as e:
                    raise Closed(f"the provider's log can't be read ({getattr(e, 'code', None) or type(e).__name__})") from None
                new |= {e["id"]: e for e in got["data"]}
                page, pages = page + 1, got["pages"]
            others = known["others"] + [[n, f"{e['created'].replace('T', ' ')} {e.get('username')}: {e['action']}"] for n, e in sorted(new.items()) if e.get("username") != PROVIDER
                                        and its.search(json.dumps([e.get(x) for x in ("entity", "secondary_entity", "message", "details")]))]
            self.know(read=max([read, *new]), others=others, looked=time.time())
        return others

    def others(self):
        """The same for the screen, as far as it is known."""
        others = self.known()["others"]
        return "".join(f"\n  {words}" for _, words in others) + (f"\nIf all of that was you: lend open --it-was-me {others[-1][0]}" if others else "")

    def unsure(self):
        """For the monitoring: how many of those there are, and one more if nobody could look for a day."""
        known = self.known()
        return len(known["others"]) + (time.time() - known.get("looked", 0) > 86400)

    def ask(self, word, key=False):
        secret, facts = self.facts()
        (to, port), known, out, said = facts["to"].rsplit(":", 1), f"{self.run}/known_disk", io.BytesIO(), "it said nothing"
        with open(f"{known}.{os.getpid()}", "w") as f:
            f.write(f"disk {facts['host key']}\n")
        os.replace(f"{known}.{os.getpid()}", known)
        try:
            far.hear(["ssh", "-F", "none", "-p", port, "-i", os.path.expanduser(os.environ.get("LEND_KEY", "~/.ssh/lend")),
                      "-o", "IdentitiesOnly=yes", "-o", f"UserKnownHostsFile={known}", "-o", "HostKeyAlias=disk", "-o", "StrictHostKeyChecking=yes",
                      "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "LogLevel=ERROR", to, word], out, 4096, 90, secret.encode() if key else b"")
        except (ValueError, ConnectionError) as e:
            said = f"no answer ({e})"
        return re.sub(r"[^ -~]", "?", out.getvalue().decode(errors="replace").strip() or said)[:200]  # (its words, on my screen)

    def open(self, mine=None):
        """Opens it if it is locked and that is safe. Says how it stands. `mine`: what I was shown, up to this number, was me."""
        if mine is not None:
            if (others := self.look()) and mine not in [n for n, _ in others]:
                raise Closed(f"{mine} is not the number of this list, so nothing was accepted:")
            with self.alone():
                self.know(others=[x for x in self.known()["others"] if x[0] > mine])
        if (stands := self.ask("status")) != "locked":
            return stands
        if self.look():
            raise Closed("locked, because the provider's log shows more than its own restarts:")
        return self.ask("open", key=True)
