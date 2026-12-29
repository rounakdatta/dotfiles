"""The other computer's encrypted disk: locked after every start, until home sends the key.

Whoever may manage that machine could start it from elsewhere and change its system disk, which is not
encrypted, so that it keeps the key as it comes in. Its provider writes down who did what. So home
sends the key by itself only if nobody but the provider has done anything to the machine since the last
time; if somebody has, even in my name, it stays locked until I say that it was me (`lend open`).

The entry (CONFIG["disk"]) has the key, and then:
  to: root@address:port
  host key: ssh-ed25519 …
  machine: its number at the provider, and those of what belongs to it (its firewall)
  since: the number of the first event that can be about it
  events: the entry with a token that may read the provider's log
"""
import json, os, re, subprocess, time, urllib.error, urllib.request

LOG = os.environ.get("LEND_EVENTS", "https://api.linode.com/v4/account/events")
PROVIDER = "Linode"  # the name it gives itself in its log


class Closed(Exception):
    pass


class Disk:
    def __init__(self, entry, store, kept, run):
        self.entry, self.store, self.run = entry, store, run
        self.path = f"{kept}/disk.json"  # {"fine": the newest event that is, "others": what others did after it}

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
        except FileNotFoundError:
            return {"fine": 0, "others": []}

    def know(self, **what):
        with open(f"{self.path}.new", "w") as f:
            json.dump(self.known() | what, f)
        os.replace(f"{self.path}.new", self.path)

    def look(self):
        """What others did to the machine since it was last fine. (The log forgets after 90 days; this doesn't.)"""
        _, facts = self.facts()
        known, new, page, pages = self.known(), [], 1, 1
        token = self.secret(facts["events"])[0]
        known["fine"] = max(known["fine"], int(facts.get("since", 0)))
        # (The provider can't be asked for all that is about one machine: in a volume attached to it, or an address moved, it comes second.)
        its = re.compile(r"\b(%s)\b" % "|".join(map(re.escape, [*facts["machine"].split(), facts["to"].split("@")[-1].rsplit(":", 1)[0]])))
        while page <= pages:
            ask = urllib.request.Request(f"{LOG}?page_size=500&page={page}", headers={"Authorization": f"Bearer {token}", "X-Filter": json.dumps({"id": {"+gt": known["fine"]}})})
            try:
                with urllib.request.urlopen(ask, timeout=30) as f:
                    got = json.load(f)
            except (OSError, ValueError) as e:
                raise Closed(f"the provider's log can't be read ({getattr(e, 'code', None) or type(e).__name__})") from None
            new += got["data"]
            page, pages = page + 1, got["pages"]
        others = known["others"] + [f"{e['created'].replace('T', ' ')} {e['username']}: {e['action']}" for e in reversed(new) if e["username"] != PROVIDER
                                    and its.search(json.dumps([e.get(x) for x in ("entity", "secondary_entity", "message", "details")]))]
        self.know(fine=max([known["fine"], *(e["id"] for e in new)]), others=others, looked=time.time())
        return others

    def ask(self, word, key=False):
        secret, facts = self.facts()
        to, port = facts["to"].rsplit(":", 1)
        with open(f"{self.run}/known_disk", "w") as f:
            f.write(f"disk {facts['host key']}\n")
        got = subprocess.run(["ssh", "-F", "none", "-p", port, "-i", os.path.expanduser(os.environ.get("LEND_KEY", "~/.ssh/lend")),
                              "-o", "IdentitiesOnly=yes", "-o", f"UserKnownHostsFile={self.run}/known_disk", "-o", "HostKeyAlias=disk", "-o", "StrictHostKeyChecking=yes",
                              "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "LogLevel=ERROR", to, word],
                             input=secret.encode() if key else b"", capture_output=True, timeout=90)
        said = got.stdout.decode(errors="replace").strip() or f"no answer ({got.stderr.decode(errors='replace').strip()[-150:]})"
        return re.sub(r"[^ -~]", "?", said)[:200]  # (its words, on my screen)

    def open(self, it_was_me=False):
        """Opens it if it is locked and that is safe. Says how it stands."""
        if it_was_me:
            self.look()
            self.know(others=[])
        if (stands := self.ask("status")) != "locked":
            return stands
        if others := self.look():
            raise Closed("\n  ".join(["locked, because the provider's log shows more than its own restarts:", *others])
                         + "\nIf all of that was you: lend open --it-was-me")
        return self.ask("open", key=True)
