#!/usr/bin/env python3
"""pass and gopass on a computer that keeps no passwords: home answers, one entry at a time.

  pass [show] NAME          pass ls [FOLDER]          pass find WORD…
  pass insert [-m] NAME     a new entry; one that exists is changed at home

It works for as long as home's connection stands (lend.py at home). Nothing is kept here.
"""
import json, os, socket, sys

HOME = os.path.expanduser(os.environ.get("BORROW_FROM", "~/.cache/lend/home.sock"))


def ask(what, name="", body=b""):
    try:
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(45)
        s.connect(HOME)
        s.sendall(json.dumps({"do": what, "name": name, "bytes": len(body)}).encode() + b"\n" + body)
        f = s.makefile("rb")
        first = f.readline()
        if not first:
            raise ConnectionError
        said = json.loads(first)
    except (OSError, ValueError):
        sys.exit("home is not connected right now, and passwords are only there. It calls again by itself, usually within a minute.")
    if "no" in said:
        sys.exit(f"{name or what}: {said['no']}")
    return f.read()


def tree(names, folder):
    folder = folder.strip("/")
    inside = [n[len(folder):].strip("/") for n in names if not folder or n.startswith(folder + "/")]
    if not inside:
        sys.exit(f"Error: {folder} is not in the password store.")
    print(folder or "Password Store")
    shown = set()
    for name in inside:
        parts = name.split("/")
        for i in range(len(parts)):
            if (path := "/".join(parts[:i + 1])) not in shown:
                shown.add(path)
                print("    " * i + "├── " + parts[i])


def main(tool, args):
    options = {a for a in args if a.startswith("-")}
    words = [a for a in args if not a.startswith("-")]
    known = {"show", "ls", "list", "find", "search", "insert", "add", "git", "sync", "help", "version"}
    what = words.pop(0) if words and words[0] in known else "show" if words else "ls"
    if options & {"--help", "-h"} or what == "help":
        return print(__doc__)
    if what in ("git", "sync"):
        return print("home keeps the store; nothing to do here")
    if what == "version":
        return print("borrowed from home")
    names = lambda: ask("names").decode().split("\n")
    if what in ("find", "search"):
        return print("\n".join(n for n in names() if all(w.lower() in n.lower() for w in words)))
    if what in ("ls", "list"):
        if "-f" in options or "--flat" in options:
            return print("\n".join(n for n in names() if n.startswith(words[0] if words else "")))
        return tree(names(), words[0] if words else "")
    if not words:
        sys.exit(__doc__)
    if what in ("insert", "add"):
        if sys.stdin.isatty() and not options & {"-m", "--multiline"}:
            import getpass
            body = getpass.getpass(f"Enter password for {words[0]}: ").encode() + b"\n"
        else:
            body = sys.stdin.buffer.read()
        if not body.strip():
            sys.exit("nothing was given to keep")
        return ask("insert", words[0], body)
    try:
        content = ask("show", words[0])
    except SystemExit as no:  # a folder, as pass itself shows one
        if "not in the password store" not in str(no):
            raise
        return tree(names(), words[0])
    lines = content.decode().split("\n")
    if tool == "gopass" and len(words) > 1:  # gopass show NAME KEY
        return print(next((x.split(":", 1)[1].strip() for x in lines if x.lower().startswith(words[1].lower() + ":")), None) or sys.exit(f"no {words[1]} in it"))
    if options & {"-o", "--password"}:
        return print(lines[0])
    sys.stdout.buffer.write(content)


if __name__ == "__main__":
    main(os.path.basename(sys.argv[0]), sys.argv[1:])
