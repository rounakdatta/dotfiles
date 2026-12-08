#!/usr/bin/env python3
"""Mutation check: each mutation breaks one rule; the test suite must FAIL for every one."""
import os, shutil, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
M = [
  ("py", "no network word needed for shell", "return stringify(ti), True\n    if tool in FILES", "return stringify(ti), False\n    if tool in FILES"),
  ("py", "no %XX decoding", "p = PCT.sub(lambda m: chr(int(m.group(1), 16)), a)", "p = a"),
  ("py", "never matches", "if \"@\" not in r or addr not in r:", "if True:"),
  ("py", "case-sensitive match (both)", "a = text.lower()\n    p = PCT.sub(lambda m: chr(int(m.group(1), 16)), a)\n    r = (a + \"\\n\" + p).lower()", "a = text\n    p = PCT.sub(lambda m: chr(int(m.group(1), 16)), a)\n    r = (a + \"\\n\" + p)"),
  ("py", "hatch never steps aside", "            os.unlink(p)\n            return True", "            os.unlink(p)\n            return False"),
  ("py", "hatch ignores session", "raw = json.dumps([event.get(\"session_id\"), tool, ti]", "raw = json.dumps([tool, ti]"),
  ("py", "files checked on old text too", "new = [ti.get(FILES[tool])]", "new = [ti.get(FILES[tool]), ti.get('old_string')]"),
  ("py", "web tools need a network word", "return stringify(ti), False", "return stringify(ti), True"),
  ("py", "unicode-aware word boundary", "re.ASCII,", "0,"),
  ("py", "sub-agents get the hatch", "if event.get(\"agent_id\"):", "if False:"),
  ("sh", "fast path misses %40 form", "-e \"${addr/@/%40}\"", ""),
  ("sh", "fast path case-sensitive", "grep -qiF", "grep -qF"),
  ("sh", "fails closed on errors (exit 2)", "[ -r \"$conf\" ] || exit 0", "[ -r \"$conf\" ] || exit 2"),
]
bad = 0
for kind, name, old, new in M:
    d = tempfile.mkdtemp(prefix="mut-")
    for f in ("claude-account-email-guard", "claude_account_email_guard.py"):
        shutil.copy2(os.path.join(HERE, f), d)
    f = os.path.join(d, "claude_account_email_guard.py" if kind == "py" else "claude-account-email-guard")
    s = open(f).read()
    if old not in s:
        print("SKIP? pattern not found:", name); bad += 1; continue
    open(f, "w").write(s.replace(old, new, 1))
    p = subprocess.run([sys.executable, "-I", os.path.join(HERE, "test_guard.py"), os.path.join(d, "claude-account-email-guard")],
                       capture_output=True, text=True, timeout=600)
    failed = [l[5:65].strip() for l in p.stdout.splitlines() if l.startswith("FAIL")]
    caught = p.returncode != 0
    bad += 0 if caught else 1
    print("%s  %-40s -> %d tests fail, e.g. %s" % ("CAUGHT " if caught else "MISSED!", name, len(failed), failed[:2]))
    shutil.rmtree(d, ignore_errors=True)
print("\nmutations missed:", bad)
sys.exit(1 if bad else 0)
