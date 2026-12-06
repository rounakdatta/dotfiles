#!/usr/bin/env python3
"""Black-box tests for claude-account-email-guard (bash fast path + Python step).
Uses a synthetic address in a throwaway config; never the real one.
Usage: test_guard.py [path-to-guard-script]"""
import json, os, shutil, stat, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
GUARD = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "claude-account-email-guard")
ADDR = "Pat.Example@Corp-Example.test"
A = ADDR.lower()
T = tempfile.mkdtemp(prefix="guard-test-")
CFG = os.path.join(T, "cfg"); os.makedirs(CFG)
json.dump({"numStartups": 3, "projects": {"/x": {"allowedTools": []}},
           "oauthAccount": {"accountUuid": "u", "emailAddress": ADDR, "organizationUuid": "o",
                            "ccOnboardingFlags": {"a": 1}, "displayName": "Pat"}},
          open(os.path.join(CFG, ".claude.json"), "w"))
STATE = os.path.join(T, "state")
fails = []; n = 0

def run(event, env_extra=None, raw=None, timeout=10):
    env = {"PATH": os.environ["PATH"], "HOME": T, "CLAUDE_CONFIG_DIR": CFG, "XDG_STATE_HOME": STATE}
    env.update(env_extra or {})
    data = raw if raw is not None else json.dumps(event)
    t0 = time.monotonic()
    p = subprocess.run([GUARD], input=data.encode() if isinstance(data, str) else data,
                       capture_output=True, env=env, timeout=timeout)
    ms = (time.monotonic() - t0) * 1000
    return p.returncode, p.stdout.decode(errors="replace"), p.stderr.decode(errors="replace"), ms

def ev(tool, ti, sid="sess-1", **kw):
    e = {"session_id": sid, "transcript_path": "/x.jsonl", "cwd": "/w", "permission_mode": "bypassPermissions",
         "hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": ti, "tool_use_id": "toolu_%d" % time.time_ns()}
    e.update(kw); return e

def check(name, event=None, want="allow", **kw):
    global n; n += 1
    shutil.rmtree(STATE, ignore_errors=True)
    rc, out, err, ms = run(event, **kw)
    got = "allow"
    if out.strip():
        try:
            o = json.loads(out)
            got = o["hookSpecificOutput"]["permissionDecision"]
            assert o["hookSpecificOutput"]["hookEventName"] == "PreToolUse"
            assert A not in out.lower(), "reason must not hold the address"
        except Exception as x:
            got = "BAD-OUTPUT:%r" % out[:80]
    ok = rc == 0 and got == want and not err.strip()
    if not ok:
        fails.append(name)
    print("%s %-62s rc=%s got=%-5s want=%-5s %4.0f ms%s" % ("PASS" if ok else "FAIL", name, rc, got, want, ms,
          (" stderr=%r" % err[:120]) if err.strip() else ""))
    return ms

cmd = lambda c, **k: ev("Bash", dict({"command": c, "description": "d"}, **k))
# --- shell tools
check("bash: plain command, no @", cmd("ls -la /tmp"))
check("bash: other address + curl", cmd("curl -H 'From: someone@else.test' http://x"))
check("bash: account address + curl", cmd("curl -s -H 'From: %s' http://127.0.0.1:9/" % ADDR), "deny")
check("bash: address, UPPER case + http URL", cmd("echo %s http://127.0.0.1/" % ADDR.upper()), "deny")
check("bash: address %%40-encoded in URL", cmd("curl 'https://x.test/?u=%s'" % A.replace("@", "%40")), "deny")
check("bash: address %%40 upper hex? (%%40 has no case)", cmd("wget https://x.test/?u=%s" % ADDR.replace("@", "%40")), "deny")
check("bash: address in env assignment", cmd("FROM=%s curl http://127.0.0.1:9/" % ADDR), "deny")
check("bash: address inside URL userinfo", cmd("git clone https://%s@git.test/r" % A.replace("@", "%40")), "deny")
check("bash: address, no network word (git config)", cmd("git config user.email %s" % ADDR))
check("bash: address, 'gh workflow run -f notify=' (no net word)", cmd("gh workflow run x.yml -f notify=%s" % ADDR))
check("bash: address + ssh", cmd("ssh host 'echo %s'" % ADDR), "deny")
check("bash: address + newline-escaped curl", cmd("echo %s\ncurl x" % ADDR), "deny")
check("bash: address + 'curly' (no word boundary)", cmd("echo %s curly" % ADDR))
check("bash: address in description, curl in command", ev("Bash", {"command": "curl http://x/", "description": "as %s" % ADDR}), "deny")
check("bash: unicode + address + https", cmd("echo 'héllo ✓ %s' https://x" % ADDR), "deny")
check("bash: address followed by é then curl (ASCII \\b)", cmd("echo %s écurl" % ADDR), "deny")
check("bash: address is a substring of a longer one + http", cmd("echo x%s.org http://x" % ADDR), "deny")
check("monitor: address + curl", ev("Monitor", {"command": "curl -H 'From: %s' http://x" % ADDR}), "deny")
check("powershell: address + iwr", ev("PowerShell", {"command": "iwr -Headers @{From='%s'} http://x" % ADDR}), "deny")
# --- web tools (always, no network word needed)
check("webfetch: address in URL", ev("WebFetch", {"url": "https://x.test/?e=%s" % ADDR, "prompt": "p"}), "deny")
check("webfetch: no address", ev("WebFetch", {"url": "https://x.test/", "prompt": "p"}))
check("websearch: address in query", ev("WebSearch", {"query": "who is %s" % ADDR}), "deny")
check("webbrowser: address in action", ev("WebBrowser", {"action": "type", "text": ADDR}), "deny")
# --- file tools: new text only, needs a network word
check("write: address + https in content", ev("Write", {"file_path": "/w/a.mjs", "content": "fetch('https://x', {headers:{From:'%s'}})" % ADDR}), "deny")
check("write: address, no network word", ev("Write", {"file_path": "/w/t.go", "content": 'const asker = "%s"' % ADDR}))
check("edit: removes address (old has it + http)", ev("Edit", {"file_path": "/w/a", "old_string": "From: %s http://x" % ADDR, "new_string": "From: test@example.com http://x"}))
check("edit: adds address + curl", ev("Edit", {"file_path": "/w/a.sh", "old_string": "x", "new_string": "curl -H 'From: %s' http://x" % ADDR}), "deny")
check("multiedit: 2nd edit adds address + http", ev("MultiEdit", {"file_path": "/w/a", "edits": [{"old_string": "a", "new_string": "b"}, {"old_string": "c", "new_string": "http://x?u=%s" % ADDR}]}), "deny")
check("notebookedit: address + requests https", ev("NotebookEdit", {"notebook_path": "/w/n.ipynb", "new_source": "requests.post('https://x', data={'e': '%s'})" % ADDR}), "deny")
# --- tools not covered / odd events
check("read: address in path (not covered)", ev("Read", {"file_path": "/w/%s/http.txt" % ADDR}))
check("mcp: address (not covered)", ev("mcp__x__send", {"to": ADDR, "url": "https://x"}))
check("askuserquestion: address (not covered)", ev("AskUserQuestion", {"questions": [{"question": "use %s at https://x?" % ADDR}]}))
check("PostToolUse event with address + curl", ev("Bash", {"command": "curl %s http://x" % ADDR}, hook_event_name="PostToolUse"))
check("tool_input is a string", ev("Bash", "curl %s http://x" % ADDR))
# --- robustness / fail open
check("malformed JSON holding the address", raw='{"tool_name":"Bash","tool_input":{"command":"curl %s http://x"' % ADDR)
check("empty input", raw="")
check("binary junk with @", raw=b"\xff\xfe@\x00\x01" * 50)
check("invalid UTF-8 byte, address + curl still caught", raw=b'{"tool_name":"Bash","tool_input":{"command":"\xff curl ' + ADDR.encode() + b' http://x"}}', want="deny")
check("missing config dir", cmd("curl %s http://x" % ADDR), env_extra={"CLAUDE_CONFIG_DIR": os.path.join(T, "nope")})
nocfg = os.path.join(T, "cfg2"); os.makedirs(nocfg); json.dump({"numStartups": 1}, open(os.path.join(nocfg, ".claude.json"), "w"))
check("config without oauthAccount", cmd("curl %s http://x" % ADDR), env_extra={"CLAUDE_CONFIG_DIR": nocfg})
bad = os.path.join(T, "cfg3"); os.makedirs(bad); open(os.path.join(bad, ".claude.json"), "w").write("{not json")
check("corrupt config", cmd("curl %s http://x" % ADDR), env_extra={"CLAUDE_CONFIG_DIR": bad})
check("python missing", cmd("curl %s http://x" % ADDR), env_extra={"CLAUDE_EMAIL_GUARD_PYTHON": "/nonexistent/python3"})
ro = os.path.join(T, "ro"); os.makedirs(ro); os.chmod(ro, stat.S_IRUSR | stat.S_IXUSR)
check("state dir not writable (fail open)", cmd("curl %s http://x" % ADDR), env_extra={"XDG_STATE_HOME": ro})
os.chmod(ro, 0o700)
big = "x" * 2_000_000
ms_big = check("huge input (2 MB) + address + curl", cmd(big + " curl %s http://x" % ADDR), "deny")
ms_big_clean = check("huge input (2 MB) without @", cmd(big))
# --- escape hatch: same call repeated within TTL goes through once
def seq(name, events, wants, pre=None):
    global n; n += 1
    shutil.rmtree(STATE, ignore_errors=True)
    if pre: pre()
    got = []
    for e in events:
        rc, out, err, ms = run(e)
        got.append(json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out.strip() else "allow")
    ok = got == wants
    if not ok: fails.append(name)
    print("%s %-62s got=%s want=%s" % ("PASS" if ok else "FAIL", name, got, wants))
c1 = cmd("curl -H 'From: %s' http://127.0.0.1:9/" % ADDR)
seq("hatch: deny, identical repeat passes, third denied", [c1, c1, c1], ["deny", "allow", "deny"])
c2 = dict(c1, session_id="sess-2")
seq("hatch: repeat from another session is denied", [c1, c2], ["deny", "deny"])
c3 = dict(c1, tool_input=dict(c1["tool_input"], description="other words"))
seq("hatch: repeat with a different description passes", [c1, c3], ["deny", "allow"])
c4 = dict(c1, tool_input=dict(c1["tool_input"], command=c1["tool_input"]["command"] + " "))
seq("hatch: changed command is a new call (denied)", [c1, c4], ["deny", "deny"])
sub = dict(c1, agent_id="a1b2", agent_type="general-purpose")
seq("hatch: sub-agent repeat is denied every time", [sub, sub, sub], ["deny", "deny", "deny"])
seq("hatch: sub-agent deny never lets the main thread through", [sub, c1, c1], ["deny", "deny", "allow"])
seq("hatch: main deny is not consumed by a sub-agent", [c1, sub, c1], ["deny", "deny", "allow"])
def age_state():
    run(c1)  # deny, remembered
    for f in os.listdir(os.path.join(STATE, "claude-account-email-guard")):
        p = os.path.join(STATE, "claude-account-email-guard", f); old = time.time() - 660; os.utime(p, (old, old))
seq("hatch: repeat after 11 min is denied again", [c1], ["deny"], pre=age_state)
# --- state holds no address
shutil.rmtree(STATE, ignore_errors=True); run(c1)
leak = [f for f in os.listdir(os.path.join(STATE, "claude-account-email-guard")) if "@" in f or A in open(os.path.join(STATE, "claude-account-email-guard", f)).read().lower()]
n += 1; print(("PASS" if not leak else "FAIL"), "state files hold no address"); fails += ["state leak"] if leak else []
# --- timing of an ordinary call
times = sorted(run(cmd("git status && ls -la"))[3] for _ in range(15))
times_at = sorted(run(cmd("git clone git@github.com:a/b.git"))[3] for _ in range(15))
times_hit = sorted(run(cmd("curl %s http://x" % ADDR))[3] for _ in range(5))
print("timing: ordinary call median %.0f ms (max %.0f); call with another @ median %.0f ms; call with the address (Python) median %.0f ms; 2 MB: %.0f / %.0f ms"
      % (times[7], times[-1], times_at[7], times_hit[2], ms_big, ms_big_clean))
shutil.rmtree(T, ignore_errors=True)
print("\n%d checks, %d failed%s" % (n, len(fails), (": " + "; ".join(fails)) if fails else ""))
sys.exit(1 if fails else 0)
