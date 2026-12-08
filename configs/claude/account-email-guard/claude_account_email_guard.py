"""claude-account-email-guard: Claude Code PreToolUse hook, decision step.

Runs only when the fast path (claude-account-email-guard) saw the signed-in
account's email address in a tool call. It denies exactly the calls Claude
Code's built-in privacy check (cc-plugin-privacy, 2.1.317+) would stop to ask
about, so an unattended agent gets an instruction at once instead of waiting
for a tap:

  - WebFetch, WebSearch, WebBrowser: the address anywhere in the input;
  - Bash, Monitor, PowerShell, Tmux: the address plus a network word (curl,
    http, ssh, ...) in the input;
  - and, so a denied agent cannot simply move the address into a script,
    Write, Edit, MultiEdit, NotebookEdit when the NEW text holds the address
    plus a network word.

The match copies the built-in one: case-insensitive, also after %XX decoding.

Escape hatch, for when the person did ask: the identical call (same session,
tool and input; a Bash description may differ) repeated within 10 minutes is
let through once, and Claude Code's own check then asks the person, once.
Sub-agents never get the hatch (their "user" is another agent, which cannot
speak for the person): they are told to report back instead.

Fails open: any error, unexpected input, missing config or overrun means no
output and exit 0, so the call goes ahead and the built-in check still applies.
"""

import hashlib
import json
import os
import re
import signal
import sys
import time

WEB = {"WebFetch", "WebSearch", "WebBrowser"}
SHELL = {"Bash", "Monitor", "PowerShell", "Tmux"}
FILES = {"Write": "content", "Edit": "new_string", "NotebookEdit": "new_source", "MultiEdit": None}
NET = re.compile(
    r"\b(curl|wget|https?|httpie|xh|nc|ncat|socat|telnet|ssh|scp|sftp|rsync|ftp|lftp"
    r"|rclone|iwr|irm|invoke-webrequest|invoke-restmethod)\b",
    re.ASCII,
)
PCT = re.compile(r"%([0-9a-f]{2})")
ESC = re.compile(r"\\(?:\\|[nrt])")
TTL = 600  # seconds a denied call stays repeatable

CALL = (
    "Stopped before it ran: this call holds the signed-in account's email address, which "
    "Claude Code will not send without the user's approval, and waiting for that stalls "
    "unattended work. Carry on without it: use a placeholder such as test@example.com, and do "
    "not move the address into a file, variable or script to get around this. Only if the user "
    "explicitly asked you to send their own address here, tell them, then repeat this exact "
    "call; it will ask them once."
)
SUBAGENT = (
    "Stopped before it ran: this call holds the signed-in account's email address, and a "
    "sub-agent may not send it. Carry on without it: use a placeholder such as "
    "test@example.com, and do not move the address into a file, variable or script to get "
    "around this. If the real address is truly needed, stop and report that to the agent that "
    "started you instead of retrying."
)
WRITE = (
    "Stopped before it ran: this edit writes the signed-in account's email address into text "
    "that talks to the network (a script, URL or request). Use a placeholder such as "
    "test@example.com instead, and do not look the address up at run time to get around this. "
    "Only if the user explicitly asked for their own address here, repeat this exact call; it "
    "will then go through."
)


def account_address():
    """The address Claude Code shows for the signed-in account, lowercased, or ''."""
    d = os.environ.get("CLAUDE_CONFIG_DIR")
    path = os.path.join(d, ".claude.json") if d else os.path.join(os.path.expanduser("~"), ".claude.json")
    with open(path, encoding="utf-8") as f:
        addr = (json.load(f).get("oauthAccount") or {}).get("emailAddress")
    return addr.lower() if isinstance(addr, str) and "@" in addr else ""


def stringify(value):
    """JSON text the way JavaScript's JSON.stringify writes it."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def text_to_check(tool, ti):
    """(text, needs a network word) for a covered tool, or None."""
    if tool in WEB:
        return stringify(ti), False
    if tool in SHELL:
        return stringify(ti), True
    if tool in FILES:
        if tool == "MultiEdit":
            edits = ti.get("edits")
            new = [e.get("new_string") for e in edits if isinstance(e, dict)] if isinstance(edits, list) else []
        else:
            new = [ti.get(FILES[tool])]
        new = [s for s in new if isinstance(s, str)]
        return (stringify(new), True) if new else None
    return None


def holds_address(text, addr, need_net):
    """The built-in check's own test (cc-plugin-privacy), on our text."""
    a = text.lower()
    p = PCT.sub(lambda m: chr(int(m.group(1), 16)), a)
    r = (a + "\n" + p).lower()
    if "@" not in r or addr not in r:
        return False
    if not need_net:
        return True
    return NET.search(ESC.sub(" ", r.replace(addr, " "))) is not None


def call_key(event, tool, ti):
    ti = {k: v for k, v in ti.items() if k != "description"}
    raw = json.dumps([event.get("session_id"), tool, ti], sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def state_dir():
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    d = os.path.join(base, "claude-account-email-guard")
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def repeated(key):
    """True once if this exact call was denied within TTL (and forget it); else remember it."""
    d = state_dir()
    now = time.time()
    for name in os.listdir(d):  # a handful of files at most
        p = os.path.join(d, name)
        try:
            if now - os.stat(p).st_mtime > TTL:
                os.unlink(p)
        except OSError:
            pass
    p = os.path.join(d, key)
    try:
        if now - os.stat(p).st_mtime <= TTL:
            os.unlink(p)
            return True
    except FileNotFoundError:
        pass
    with open(p, "w"):
        pass
    return False


def decide(event):
    tool = event.get("tool_name")
    ti = event.get("tool_input")
    if event.get("hook_event_name", "PreToolUse") != "PreToolUse" or not isinstance(tool, str) or not isinstance(ti, dict):
        return None
    found = text_to_check(tool, ti)
    if found is None:
        return None
    addr = account_address()
    if not addr or not holds_address(found[0], addr, found[1]):
        return None
    if event.get("agent_id"):  # a sub-agent: no hatch, and nothing remembered
        reason = SUBAGENT
    elif repeated(call_key(event, tool, ti)):
        return None
    else:
        reason = WRITE if tool in FILES else CALL
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def main():
    signal.signal(signal.SIGALRM, lambda *_: os._exit(0))
    signal.alarm(3)
    out = decide(json.loads(sys.stdin.read()))
    if out is not None:
        sys.stdout.write(json.dumps(out))
        sys.stdout.flush()


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        pass
    os._exit(0)
