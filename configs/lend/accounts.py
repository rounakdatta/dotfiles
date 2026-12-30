"""The accounts that chats run on, the same on both computers: one that is added here is there a minute later.

A Claude or ChatGPT sign-in renews itself, and each renewal ends the one before it. Two computers that hold the same one would
sign each other out. So home holds it and renews it, and the other one gets what is valid now, without what it takes to renew
it, and again after each renewal. API keys never change; those just go there.

It is a one-way street: an account that is added there stays there. If it came here, whoever has that machine could have the
chats at home run on an account of theirs, and read them. (moving.py keeps it for the machine after that one.)

The accounts are those of Paseo's plugin seamless-claude-accounts, in its own files.
"""
import contextlib, glob, hashlib, io, json, os, re, subprocess, time

HOME = os.path.expanduser("~")
DATA = ".local/share/seamless-claude-accounts"
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}", re.I)
LATER = 30 * 86400_000  # there it seems valid for so much longer: it can't renew it, so it shouldn't try. Home sees to it that it never is out of date
SOON = 270  # seconds before its end: from five minutes on, Claude Code renews it when it runs
RENEW = ["claude", "-p", "--model", "claude-haiku-5-5", "--max-turns", "1", "--strict-mcp-config", "--setting-sources", "", "Say ok"]


def read(path):
    with contextlib.suppress(OSError, ValueError), open(path) as f:
        got = json.load(f)
        return got if isinstance(got, dict) else {}
    return {}


def text(path):
    with contextlib.suppress(OSError, UnicodeDecodeError), open(path) as f:
        return f.read()


def seats():
    """The Claude accounts here: {name: (its sign-in, whose it is, the folder in which chats use it)}. The newest one counts: chats renew it where they run."""
    out, seat = {}, read(f"{HOME}/{DATA}/default-seat.json")
    for profile in sorted(glob.glob(f"{HOME}/.claude-*")):
        name = os.path.basename(profile).removeprefix(".claude-")
        if not NAME.fullmatch(name) or not os.path.isdir(profile):
            continue
        found = []
        for folder in (f"{HOME}/.claude", f"{HOME}/{DATA}/accounts/{name}", profile):
            login = read(f"{folder}/.credentials.json").get("claudeAiOauth")
            if not isinstance(login, dict) or not login.get("accessToken") or not login.get("refreshToken") or str(login["refreshToken"]).startswith("lent-"):
                continue
            if folder == f"{HOME}/.claude" and (seat.get("owner"), seat.get("refresh")) != (name, hashlib.sha256(login["refreshToken"].encode()).hexdigest()):
                continue  # (another one's, or nobody knows whose)
            found.append((int(login.get("expiresAt") or 0), login, folder))
        if found:
            _, login, _ = max(found, key=lambda x: x[0])
            out[name] = login, read(f"{profile}/.claude.json").get("oauthAccount"), found[0][2]
    return out


def lent_seat(name, login):
    return {k: v for k, v in login.items() if k in ("accessToken", "scopes", "subscriptionType", "rateLimitTier")} | {
        "refreshToken": f"lent-{name}", "expiresAt": int(login.get("expiresAt") or 0) + LATER}


def lent_plan(path):
    """A ChatGPT sign-in. (Codex renews one that is eight days old, so there it is never older than a day.)"""
    auth = read(path)
    tokens = auth.get("tokens")
    if auth.get("auth_mode", "chatgpt") != "chatgpt" or auth.get("OPENAI_API_KEY") or not isinstance(tokens, dict) or not tokens.get("access_token") or str(tokens.get("refresh_token", "")).startswith("lent"):
        return None
    return json.dumps(auth | {"tokens": tokens | {"refresh_token": "lent"}, "last_refresh": time.strftime("%Y-%m-%dT00:00:00Z", time.gmtime())})


def mine():
    """All of them, as they are lent."""
    files = {}
    for path in (".codex/auth.json", *(os.path.relpath(x, HOME) for x in glob.glob(f"{HOME}/{DATA}/profiles/*/codex/auth.json"))):
        if plan := lent_plan(f"{HOME}/{path}"):
            files[path] = plan
    for base in (DATA, *(f"{DATA}/profiles/{os.path.basename(x)}" for x in glob.glob(f"{HOME}/{DATA}/profiles/*") if NAME.fullmatch(os.path.basename(x)))):
        for path in (f"{base}/keys/claude/api-key", f"{base}/keys/codex/auth.json"):
            if (key := text(f"{HOME}/{path}")) and len(key) < 8192:
                files[path] = key
    order = read(f"{HOME}/{DATA}/state.json").get("order")
    return {"seats": {n: {"login": lent_seat(n, login), "account": account} for n, (login, account, _) in seats().items()}, "files": files, "order": order if isinstance(order, list) else None}


# (there. What is signed in there by itself stays as it is; what was lent and is gone at home goes)
TAKE = '''import glob, json, os, shutil, sys, tempfile
HOME, want, done = os.path.expanduser("~"), json.load(sys.stdin), []
DATA = HOME + "/%s"
def read(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}
def put(path, content):
    try:
        with open(path) as f:
            if f.read() == content:
                return
    except (OSError, UnicodeDecodeError):
        pass
    todo = []
    folder = os.path.dirname(path)
    while not os.path.isdir(folder):
        todo.append(folder)
        folder = os.path.dirname(folder)
    for x in reversed(todo):
        os.mkdir(x, 0o700)
    fd, new = tempfile.mkstemp(dir=os.path.dirname(path))
    with os.fdopen(fd, "w") as f:
        f.write(content)
    os.replace(new, path)
    done.append(os.path.relpath(path, HOME))
def login(path):
    x = read(path).get("claudeAiOauth")
    return x if isinstance(x, dict) else {}
lent = lambda x: str(x.get("refreshToken", "")).startswith("lent-")
live = [HOME + "/.claude/.credentials.json", *glob.glob(DATA + "/accounts/*/.credentials.json")]
for name, x in want["seats"].items():
    d = HOME + "/.claude-" + name
    has = login(d + "/.credentials.json")
    if has and not lent(has):
        continue
    for path in (d + "/.credentials.json", *(p for p in live if login(p).get("refreshToken") == x["login"]["refreshToken"])):
        put(path, json.dumps(read(path) | {"claudeAiOauth": x["login"]}))
    if x["account"]:
        put(d + "/.claude.json", json.dumps(read(d + "/.claude.json") | {"oauthAccount": x["account"]}))
for path in glob.glob(HOME + "/.claude-*/.credentials.json"):
    has = login(path)
    if lent(has) and has["refreshToken"][5:] not in want["seats"]:
        for p in live:
            if login(p).get("refreshToken") == has["refreshToken"]:
                put(p, json.dumps({k: v for k, v in read(p).items() if k != "claudeAiOauth"}))
        shutil.rmtree(os.path.dirname(path))
        done.append(os.path.relpath(path, HOME))
known = HOME + "/.local/share/lend/lent-files.json"
before = read(known)
for path, content in want["files"].items():
    had = read(HOME + "/" + path) if path.endswith("auth.json") else {}
    if had.get("tokens") and not str(had["tokens"].get("refresh_token", "")).startswith("lent"):
        continue
    put(HOME + "/" + path, content)
for path in before:
    if path not in want["files"] and os.path.exists(HOME + "/" + path):
        os.remove(HOME + "/" + path)
        done.append(path)
if sorted(before) != sorted(want["files"]):
    put(known, json.dumps({x: 1 for x in want["files"]}))
state = read(DATA + "/state.json")
if want["order"] and state and state.get("order") != want["order"]:
    put(DATA + "/state.json", json.dumps(state | {"order": want["order"]}, indent=2) + "\\n")
print(json.dumps(done))''' % DATA


class Accounts:
    """`receive(command, file, most, timeout, given)`: as in lend.py."""

    def __init__(self, receive):
        self.receive, self.last, self.tried, self.trouble = receive, None, {}, []

    def renew(self):
        """One that ends within minutes and that no chat here is using is renewed here now, by the program that always does it."""
        ends = lambda login: int(login.get("expiresAt") or 0) / 1000
        self.trouble = [f"{n} ended {time.strftime('%F %H:%M', time.localtime(ends(x)))} and was not renewed: sign in to it here again" for n, (x, _, _) in seats().items()
                        if ends(x) < time.time() - 60 and n in self.tried]
        for name, (login, _, folder) in seats().items():
            if ends(login) - time.time() > SOON or time.time() - self.tried.get(name, 0) < 600:
                continue
            self.tried[name] = time.time()
            with contextlib.suppress(OSError, subprocess.SubprocessError):  # (if it is at its limit it says so, and is renewed all the same)
                subprocess.run(["nice", "-n", "10", *RENEW], cwd="/", env={k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "CLAUDE"))} | {"CLAUDE_CONFIG_DIR": folder},
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=120)

    def round(self, connection=None):
        """Lends them if anything changed since, or if this is another connection. What changed there."""
        self.renew()
        now = connection, json.dumps(mine(), sort_keys=True)
        if now == self.last:
            return []
        out = io.BytesIO()
        self.receive("python3 -c '" + TAKE.replace("'", "'\\''") + "'", out, 1 << 20, 60, now[1].encode())
        self.last = now
        return json.loads(out.getvalue())
