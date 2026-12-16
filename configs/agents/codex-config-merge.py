"""Sets declared top-level keys in Codex's config.toml and keeps the rest.

Codex writes to the same file (hook trust, project trust), so it is merged
into rather than owned: usage, codex-config-merge.py <config.toml> <keys.json>.
A file that is not TOML is left as it is, and the exit status says so.
"""
import json
import os
import sys
import tempfile

import tomlkit

path, declared = sys.argv[1:]
with open(declared, encoding="utf-8") as f:
    wanted = json.load(f)
try:
    with open(path, encoding="utf-8") as f:
        text = f.read()
    mode = os.stat(path).st_mode & 0o777
except FileNotFoundError:
    text, mode = "", 0o600

doc = tomlkit.parse(text)
for key, value in wanted.items():
    if doc.get(key) != value:
        doc[key] = value
merged = tomlkit.dumps(doc)
if merged != text:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".config.toml.")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(merged)
    os.chmod(temp, mode)
    os.replace(temp, path)
