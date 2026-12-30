"""python3 test_accounts.py: the accounts of one computer, lent to another, renewed, changed and removed."""
import contextlib, glob, hashlib, json, os, shutil, subprocess, sys, tempfile, time

T = tempfile.mkdtemp()
HOME, THERE = f"{T}/home", f"{T}/there"
os.environ["HOME"] = HOME
[os.makedirs(x) for x in (HOME, THERE, f"{T}/bin")]
sys.dont_write_bytecode = True
import accounts
from accounts import DATA, LATER

bad, sent = [], []
hours = lambda n: int((time.time() + n * 3600) * 1000)


def check(what, right, *seen):
    print("ok  " if right else "BAD ", what, "" if right else seen, flush=True)
    right or bad.append(what)


def write(path, content, home=HOME):
    os.makedirs(os.path.dirname(f"{home}/{path}"), mode=0o700, exist_ok=True)
    with open(f"{home}/{path}", "w") as f:
        f.write(content if isinstance(content, str) else json.dumps(content))


def there(path):
    with contextlib.suppress(FileNotFoundError), open(f"{THERE}/{path}") as f:
        said = f.read()
        return json.loads(said) if said[:1] == "{" else said


def receive(command, f, most, timeout=60, given=b""):
    sent.append(given.decode())
    done = subprocess.run(["sh", "-c", command], input=given, env=os.environ | {"HOME": THERE}, capture_output=True)
    if done.returncode:
        raise ValueError(done.stderr.decode())
    return f.write(done.stdout[:most])


login = lambda who, ends: {"accessToken": f"at-{who}", "refreshToken": f"REFRESH-{who}", "expiresAt": ends, "refreshTokenExpiresAt": hours(900), "scopes": ["user:inference"], "subscriptionType": "team"}
seat = lambda name: f".claude-{name}/.credentials.json"
write(seat("one"), {"claudeAiOauth": login("one-old", hours(1)), "mcpOAuth": {"x": "SECRET"}}), write(".claude-one/.claude.json", {"oauthAccount": {"accountUuid": "1"}, "projects": "PRIVATE"})
write(f"{DATA}/accounts/one/.credentials.json", {"claudeAiOauth": login("one", hours(7))})  # (chats renew it where they run)
write(seat("two"), {"claudeAiOauth": login("two", hours(5))}), write(".claude/.credentials.json", {"claudeAiOauth": login("two-new", hours(6))})
write(f"{DATA}/default-seat.json", {"owner": "two", "refresh": hashlib.sha256(b"REFRESH-two-new").hexdigest()})
write(".claude-mem/x", "no account"), write(".claude-empty/.credentials.json", {})
write(".codex/auth.json", {"auth_mode": "chatgpt", "OPENAI_API_KEY": None, "tokens": {"access_token": "plan", "refresh_token": "REFRESH-plan", "account_id": "a"}, "last_refresh": "2026-01-01T00:00:00Z"})
write(f"{DATA}/profiles/k/keys/claude/api-key", "sk-ant-key\n"), write(f"{DATA}/profiles/k/keys/codex/auth.json", {"auth_mode": "apikey", "OPENAI_API_KEY": "sk-key"})
write(f"{DATA}/state.json", {"order": ["two", "one", "@codex", "@claude-key/k"], "workspaces": {"PRIVATE": 1}})
write(f"{DATA}/state.json", {"order": ["x"], "workspaces": {"its": "own"}}, THERE)
write(".claude.json", {"its": "own"}, THERE)

lent = accounts.Accounts(receive)
lent.round("first")
of = lambda name: (there(seat(name)) or {}).get("claudeAiOauth", {})
check("each account is there, as it is now", (of("one")["accessToken"], of("two")["accessToken"]) == ("at-one", "at-two-new"), of("one"), of("two"))
check("nothing that would renew it, and nothing else, went over", "REFRESH" not in sent[0] and "SECRET" not in sent[0] and "PRIVATE" not in sent[0], sent[0])
check("so it does not try to", of("one")["refreshToken"] == "lent-one" and of("one")["expiresAt"] > hours(7) + LATER - 9999 and "refreshTokenExpiresAt" not in of("one"))
check("whose it is", there(".claude-one/.claude.json") == {"oauthAccount": {"accountUuid": "1"}})
check("ChatGPT, not to be renewed there", there(".codex/auth.json")["tokens"] == {"access_token": "plan", "refresh_token": "lent", "account_id": "a"} and there(".codex/auth.json")["last_refresh"][:10] == time.strftime("%F", time.gmtime()), there(".codex/auth.json"))
check("the keys", there(f"{DATA}/profiles/k/keys/claude/api-key") == "sk-ant-key\n" and there(f"{DATA}/profiles/k/keys/codex/auth.json")["OPENAI_API_KEY"] == "sk-key")
check("their order, and the rest of that as it was", there(f"{DATA}/state.json") == {"order": ["two", "one", "@codex", "@claude-key/k"], "workspaces": {"its": "own"}}, there(f"{DATA}/state.json"))
check("only accounts", not glob.glob(f"{THERE}/.claude-mem") + glob.glob(f"{THERE}/.claude-empty"))
check("the plugin takes them: only its user may read them", not any(os.stat(x).st_mode & 0o77 for x in (f"{THERE}/{seat('one')}", f"{THERE}/{DATA}/profiles/k", f"{THERE}/{DATA}/profiles/k/keys/claude", f"{THERE}/{DATA}/profiles/k/keys/claude/api-key")))
check("nothing changed: nothing is asked", lent.round("first") == [] and len(sent) == 1)
check("another connection: once more, and nothing changes there", lent.round("second") == [] and len(sent) == 2)

# -- the plugin there uses one, and home renews it ------------------------------------------------------
write(f"{DATA}/accounts/one/.credentials.json", there(seat("one")) | {"mcpOAuth": "its own"}, THERE), write(".claude/.credentials.json", there(seat("two")), THERE)
write(f"{DATA}/accounts/one/.credentials.json", {"claudeAiOauth": login("one-renewed", hours(8))})
lent.round("second")
live = there(f"{DATA}/accounts/one/.credentials.json")
check("renewed here: new there, where chats use it as well", of("one")["accessToken"] == live["claudeAiOauth"]["accessToken"] == "at-one-renewed" and live["mcpOAuth"] == "its own", live)
check("and no other one", there(".claude/.credentials.json")["claudeAiOauth"]["accessToken"] == "at-two-new")
write(".claude/.credentials.json", {"claudeAiOauth": login("nobody-knows-whose", hours(9))})
check("a sign-in here that may be another one's is not lent as this one", accounts.mine()["seats"]["two"]["login"]["accessToken"] == "at-two")

# -- what is signed in there by itself ----------------------------------------------------------------------
write(seat("three"), {"claudeAiOauth": login("theirs", hours(3))}, THERE), write(seat("three"), {"claudeAiOauth": login("mine", hours(3))}), write(seat("four"), {"claudeAiOauth": login("four", hours(3))}, THERE)
write(".codex/auth.json", {"auth_mode": "chatgpt", "tokens": {"access_token": "its own", "refresh_token": "its own"}}, THERE)
lent.round("second")
check("stays as it is", of("three")["accessToken"] == "at-theirs" and there(".codex/auth.json")["tokens"]["access_token"] == "its own")
check("and never comes here", not os.path.exists(f"{HOME}/.claude-four") and accounts.seats()["three"][0]["accessToken"] == "at-mine")

# -- gone here ----------------------------------------------------------------------------------------------
shutil.rmtree(f"{HOME}/.claude-one"), shutil.rmtree(f"{HOME}/{DATA}/profiles/k")
lent.round("second")
check("gone there, also where chats used it", of("one") == {} and "claudeAiOauth" not in there(f"{DATA}/accounts/one/.credentials.json") and there(f"{DATA}/accounts/one/.credentials.json")["mcpOAuth"] == "its own" and there(f"{DATA}/profiles/k/keys/claude/api-key") is None)
check("but not its own", of("three")["accessToken"] == "at-theirs" and of("four")["accessToken"] == "at-four" and there(".codex/auth.json"))
check("one that was lent is never lent on", accounts.lent_plan(f"{THERE}/.codex/auth.json") and not accounts.lent_plan(f"{T}/none"))

# -- renewed in time -----------------------------------------------------------------------------------------
with open(f"{T}/bin/claude", "w") as f:  # (it renews its sign-in when it starts, and then may be at its limit)
    f.write(f'''#!/usr/bin/env python3
import json, os, time
p = os.environ["CLAUDE_CONFIG_DIR"] + "/.credentials.json"
open("{T}/ran", "a").write(p + "\\n")
if not os.path.exists("{T}/broken"):
    x = json.load(open(p)); x["claudeAiOauth"] |= {{"accessToken": "at-fresh", "expiresAt": int((time.time() + 28800) * 1000)}}; json.dump(x, open(p, "w"))
raise SystemExit(1)
''')
os.chmod(f"{T}/bin/claude", 0o755)
os.environ["PATH"] = f"{T}/bin:{os.environ['PATH']}"
ran = lambda: open(f"{T}/ran").read().split() if os.path.exists(f"{T}/ran") else []
shutil.rmtree(f"{HOME}/.claude-three"), lent.round("second")
check("one that is good for hours is left alone", ran() == [])
write(seat("two"), {"claudeAiOauth": login("two", hours(.05))})
lent.round("second")
check("one that ends within minutes is renewed, and there at once", ran() == [f"{HOME}/{seat('two')}"] and of("two")["accessToken"] == "at-fresh" and not lent.trouble, ran(), of("two"), lent.trouble)
write(seat("two"), {"claudeAiOauth": login("two", hours(-1))}), open(f"{T}/broken", "w").close(), lent.tried.clear()
lent.round("second"), lent.round("second")
check("one that can't be is said, and not tried all the time", len(ran()) == 2 and "two ended" in str(lent.trouble) and "sign in" in str(lent.trouble), ran(), lent.trouble)

shutil.rmtree(T)
print("all right" if not bad else f"{len(bad)} bad: {bad}")
sys.exit(bool(bad))
