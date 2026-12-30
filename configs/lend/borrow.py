#!/usr/bin/env python3
"""pass and gopass on a computer that keeps no passwords: home answers, one entry at a time.

  pass [show] NAME          pass ls [FOLDER]          pass find WORD…
  pass insert [-m] NAME     a new entry; one that exists is changed at home
  pass git push             home sends its store to where it always goes

It works for as long as home's connection stands (lend.py at home). Nothing is kept here.
"""
import json, os, socket, sys

HOME = os.path.expanduser(os.environ.get("BORROW_FROM", "~/.cache/lend/home.sock"))
LARGEST = 1 << 20
# command -> the options that change nothing here
KNOWN = {"show": {"-o", "--password", "-n", "--noparsing", "-u", "--unsafe", "-f", "--force", "--nosync"}, "ls": {"-f", "--flat"}, "find": set(),
         "insert": {"-m", "--multiline", "-e", "--echo", "-f", "--force"}, "git": set(), "sync": set(), "version": set()}
SAME = {"list": "ls", "search": "find", "add": "insert"}
AT_HOME = {"init", "edit", "generate", "rm", "remove", "delete", "mv", "rename", "cp", "copy", "grep", "otp", "create", "new", "cat"}


def ask(what, name="", body=b""):
    gone = "home is not connected right now, and passwords are only there. It calls again by itself, usually within a minute."
    try:
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(45)
        s.connect(HOME)
        s.sendall(json.dumps({"do": what, "name": name, "bytes": len(body)}).encode() + b"\n" + body)
        f = s.makefile("rb")
        said = json.loads(f.readline() or "x")
        content = f.read()
    except (OSError, ValueError):
        sys.exit(gone)
    if "no" in said:
        sys.exit(f"{name or what}: {said['no']}")
    if len(content) != said.get("bytes", len(content)):
        sys.exit(f"{name or what}: the connection was lost on the way, and this is not all of it. Ask again")
    return content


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
    if options & {"--help", "-h"} or words[:1] == ["help"]:
        return print(__doc__)
    what = SAME.get(words[0], words[0]) if words else "version" if "--version" in options else "ls"
    if what in AT_HOME:
        sys.exit(f"{tool} {what} works only at home")
    if what not in KNOWN:
        what = "show"
    elif words:
        words.pop(0)
    if what == "git":  # (its options are git's)
        if words != ["push"] or options:
            sys.exit(f"the store's git is at home. From here only `{tool} git push` works")
        return ask("push")
    if odd := options - KNOWN[what] - {"--version"}:  # above all -c: there is no clipboard here, and a password on the screen is not what was asked for
        sys.exit(f"{tool} {what} knows no {' '.join(sorted(odd))} here")
    if what == "sync":
        return ask("push")
    if what == "version":
        return print("borrowed from home")
    names = lambda: ask("names").decode().split("\n")
    if what == "find":
        return print("\n".join(n for n in names() if any(w.lower() in n.lower() for w in words)))
    if what == "ls":
        if options:
            return print("\n".join(n for n in names() if n.startswith(words[0] if words else "")))
        return tree(names(), words[0] if words else "")
    if not words:
        sys.exit(__doc__)
    if what == "insert":
        whole = tool == "gopass" or options & {"-m", "--multiline"}
        if sys.stdin.isatty() and not options & {"-m", "--multiline"}:
            import getpass
            body = getpass.getpass(f"Enter password for {words[0]}: ").encode() + b"\n"
        else:
            body = sys.stdin.buffer.read(LARGEST + 1) if whole else sys.stdin.buffer.readline(LARGEST + 1)
        if len(body) > LARGEST:
            sys.exit("too large for an entry: it may have 1 MB")
        if not body.strip():
            sys.exit("nothing was given to keep")
        return ask("insert", words[0], body)
    try:
        content = ask("show", words[0])
    except SystemExit as no:  # a folder, as pass itself shows one
        if "not in the password store" not in str(no):
            raise
        return tree(names(), words[0])
    lines = content.split(b"\n")
    if tool == "gopass" and len(words) > 1:  # gopass show NAME KEY
        found = [x.split(b":", 1)[1].strip() for x in lines if x.lower().startswith(words[1].lower().encode() + b":")]
        content = found[0] + b"\n" if found else sys.exit(f"no {words[1]} in it")
    elif options & {"-o", "--password"}:
        content = lines[0] + b"\n"
    sys.stdout.buffer.write(content)


if __name__ == "__main__":
    main(os.path.basename(sys.argv[0]), sys.argv[1:])
