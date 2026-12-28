#!/usr/bin/env python3
"""python3 test_offload.py                the parts, by themselves
   LIVE=offload python3 test_offload.py   also that command as a whole, with the machines it is set up with"""
import glob, json, os, shutil, signal, subprocess, sys, tempfile, threading, time, unittest, urllib.request

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import offload

LIVE = os.environ.get("LIVE")


class Project(unittest.TestCase):
    """A small git repository in /tmp, removed afterwards."""

    def setUp(self):
        self.at = tempfile.mkdtemp(prefix="offload-test-", dir="/tmp")
        self.addCleanup(shutil.rmtree, self.at, True)
        self.write("a.txt", "one\n")
        subprocess.run(["git", "init", "-q", self.at], check=True)

    def write(self, name, text, mode=0o644, at=""):
        path = f"{at or self.at}/{name}"
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, mode)
        return path

    def read(self, name):
        return offload.read(os.path.join(self.at, name))


class Parts(Project):
    def setUp(self):
        super().setUp()
        home = tempfile.mkdtemp(prefix="offload-test-", dir="/var/tmp")
        self.addCleanup(shutil.rmtree, home, True)
        self.set("HOME", home)
        self.set("STATE", f"{home}/.cache/offload")
        self.set("MADE_THERE", f"{home}/.cache/offload/made-there")
        self.set("config", lambda: {"keepHere": ["~/work"], "workers": ""})
        self.set("IN_THE_IMAGE", (f"{home}/.nix-profile",))
        os.environ["HOME"] = home
        for path in ("personal/site/.git/HEAD", "personal/site/src/x.js", "personal/lib/node_modules/@a/b/i.js", "personal/lib/node_modules/c/i.js", "personal/lib/y.js",
                     "work/thing/x.py", ".config/x/y", ".cache/scratch/try/run.py", ".nix-profile/bin/chrome"):
            self.write(path, "", at=home)
        self.home = home

    def set(self, name, value):
        self.addCleanup(setattr, offload, name, getattr(offload, name))
        setattr(offload, name, value)

    def needs(self, command, cwd="personal/site", extra=(), **expected):
        """Checks what a command needs: folders, files, outputs, private. The project it is in goes without saying."""
        n = offload.Needs([command], f"{self.home}/{cwd}".rstrip("/"), extra)
        got = {k: sorted(p.replace(self.home, "~") for p in getattr(n, k) if p != f"{self.home}/personal/site") for k in ("folders", "files", "outputs", "private")}
        self.assertEqual({k: v for k, v in got.items() if v}, expected, command)

    def test_what_a_command_needs(self):
        self.needs("npm test", "personal/site/src")  # the whole repository, from anywhere in it
        self.needs("node ~/.cache/scratch/try/run.py; ls $HOME/.nix-profile/bin/chrome /usr/bin", folders=["~/.cache/scratch/try"])
        self.needs("node -e 'require(\"~/personal/lib/node_modules/@a/b\")'", folders=["~/personal/lib/node_modules"])  # with the packages that one needs
        self.needs("cp x ~/personal/site/new/y ~/.cache/scratch/try2/deep/out", outputs=["~/.cache/scratch/try2"])
        self.needs("shoot file://$HOME/.cache/scratch/try/page.html", folders=["~/.cache/scratch/try"])
        self.needs("x", extra=["~/.cache/scratch/try2/out.txt"], outputs=["~/.cache/scratch/try2"])
        self.write("personal/site/shoot.mjs", f"import './more.mjs'\nsave('{self.home}/.cache/scratch/shots/1.png')", at=self.home)
        self.write("personal/site/more.mjs", f"read('{self.home}/.cache/scratch/try/run.py')", at=self.home)
        self.needs("node shoot.mjs", folders=["~/.cache/scratch/try"], outputs=["~/.cache/scratch/shots"])  # what a script names, also one that goes along anyway
        self.set("LARGE", 100)
        self.write(".cache/scratch/try/film", "x" * 200, at=self.home)
        self.needs("node ~/.cache/scratch/try/run.py", files=["~/.cache/scratch/try/run.py"])  # only the script itself, from a large folder

    def test_from_a_folder_of_projects(self):
        self.needs("ls site/src lib", "personal", folders=["~/personal/lib"])
        self.needs("cd site/src && find . -name '*.js'", "personal")
        self.needs("cd ~/personal && cd lib && cat ./y.js", "personal/site", folders=["~/personal/lib"])
        self.needs("rg foo", "personal")
        self.needs("find . -name foo", "personal", private=["~/personal"])  # all of them: that is too much
        self.needs("cd /tmp && ls", "personal")

    def test_worktrees_and_links(self):
        self.write(".cache/scratch/tree/.git", f"gitdir: {self.home}/personal/site/.git/worktrees/tree", at=self.home)
        self.write("personal/site/node_modules/i.js", "", at=self.home)
        os.symlink("../site/node_modules", f"{self.home}/personal/lib/linked")
        os.symlink("../../../personal/lib/linked", f"{self.home}/.cache/scratch/tree/node_modules")
        n = offload.Needs(["npm test"], f"{self.home}/.cache/scratch/tree")
        self.assertEqual({p.replace(self.home, "~") for p in n.folders | n.files},
                         {"~/.cache/scratch/tree", "~/personal/site/.git", "~/personal/lib", "~/personal/site/node_modules"}, "every step of the way")

    def test_what_must_not_leave(self):
        for command, private in {"cat ~/.config/x/y": "~/.config/x/y", "ls ~/work/thing": "~/work/thing", "du -sh ~/personal": "~/personal", "find ~ -size +1G": "~", "ls ../../.config": "~/.config"}.items():
            self.needs(command, private=[private])
        self.needs("ls", "work/thing", private=["~/work/thing"])
        self.needs("ls", ".config/x", private=["~/.config/x"])
        self.needs("ls", extra=["~/work/thing/x.py"], private=["~/work/thing/x.py"])
        os.symlink(f"{self.home}/.config", f"{self.home}/personal/lib/conf")
        self.needs("cat ~/personal/lib/conf/x/y", private=["~/personal/lib/conf/x/y"])

    def test_copies_of_what_must_not_leave(self):
        self.write("work/thing/.git/config", '[remote "origin"]\n\turl = git@github.com:Acme/thing.git\n', at=self.home)
        self.write(".cache/scratch/clone/.git/config", '[remote "origin"]\n\turl = https://github.com/acme/other\n', at=self.home)
        self.write(".cache/scratch/by path/.git/config", f'[remote "origin"]\n\turl = {self.home}/work/thing\n', at=self.home)
        self.assertTrue(offload.stays_here(f"{self.home}/.cache/scratch/by path/.git"))
        self.write(".cache/scratch/mine/.git/config", '[remote "origin"]\n\turl = https://github.com/me/acme.git\n', at=self.home)
        self.write(".cache/scratch/task/tree/.git", f"gitdir: {self.home}/work/thing/.git/worktrees/tree", at=self.home)
        self.write(".cache/scratch/deep/a/b/c/d/e/.git/config", '[remote "origin"]\n\turl = git@github.com:acme/deep\n', at=self.home)
        self.needs("ls ~/.cache/scratch/deep", folders=["~/.cache/scratch/deep"], private=["~/.cache/scratch/deep/a/b/c/d/e"])
        self.needs("ls ~/.cache/scratch/clone ~/.cache/scratch/mine", folders=["~/.cache/scratch/clone", "~/.cache/scratch/mine"], private=["~/.cache/scratch/clone"])
        self.needs("ls ~/.cache/scratch/task", folders=["~/.cache/scratch/task"], private=["~/.cache/scratch/task/tree"])
        slug = offload.re.sub("[^A-Za-z0-9]", "-", self.home)
        for path, broad, goes in (("", True, False), (f"/{slug}-personal", True, False), (f"/{slug}-personal/chat", True, False), (f"/{slug}-personal/chat/scratchpad", False, True),
                                  (f"/{slug}-work-thing/chat/scratchpad", False, False)):
            self.assertEqual((offload.is_broad(p := f"/tmp/claude-1000{path}"), offload.may_go(p)), (broad, goes), p)

    def test_secrets(self):
        names = (".env", ".env.local", ".env-prod", "prod.env", ".env.example", "x.pem", "x.pub", "a.key", "keys.js", "id_rsa", "id_rsa.pub", "env", "node_modules/x/a.pem", "chart/templates/secrets.yaml", "chart/secrets.yaml", "chart/templates/.env", ".env/templates/secrets.yaml", ".next/standalone/.env", "a/.env/prod")
        self.assertEqual([n for n in names if offload.is_secret(n)], [".env", ".env.local", ".env-prod", "prod.env", "x.pem", "a.key", "id_rsa", "chart/secrets.yaml", "chart/templates/.env", ".env/templates/secrets.yaml", ".next/standalone/.env", "a/.env/prod"])
        self.assertTrue(offload.is_secret("chart/templates/secrets.yaml", offload.state_of(self.write("chart/templates/secrets.yaml", "", 0o600))), "only its owner may read it")
        shutil.rmtree(f"{self.at}/chart")
        for name in (".env", ".npmrc", "app/[id]/t.pem", "node_modules/x/.env", "b/.env/one"):
            self.write(name, "")
        for name in ("mine.txt", "app/mine.txt", "py/site-packages/x.py"):
            self.write(name, "", 0o600)
        subprocess.run(["git", "-C", self.at, "add", ".npmrc", "app"], check=True)
        self.assertEqual({p[len(self.at) + 1:]: kept for p, kept in offload.secrets_in(self.at).items()},
                         {".env": False, ".npmrc": True, "app/[id]/t.pem": True, "b/.env/one": False, "mine.txt": False, "app/mine.txt": True}, "git keeps three of them")

    def test_what_stays_unless_named(self):
        site = f"{self.home}/personal/site"
        for name in (".env", "out/.env", "out/mine.txt", "mine.txt"):
            self.write(name, "", 0o600, at=site)
        for extra, stay in {"": [".env", "mine.txt", "out/.env", "out/mine.txt"], "/.env": ["mine.txt", "out/.env", "out/mine.txt"], "/out": [".env", "mine.txt", "out/.env"], "/": [".env", "mine.txt", "out/.env", "out/mine.txt"]}.items():
            offload.tree.cache_clear()
            sending = offload.Sending("1", self.machine(), offload.Needs(["x"], site, [site + extra] if extra else []))
            self.assertEqual(sorted(p[len(site) + 1:] for p in sending.hidden), stay, extra)
            self.assertEqual({p[len(site) + 1:] for p in sending.lent}, {"/.env": {".env"}, "/out": {"out/mine.txt"}}.get(extra, set()))
        sending.remember({f"{site}/{name}": offload.state_of(f"{site}/{name}") for name in (".env", "mine.txt", "out/mine.txt")})
        self.write("mine.txt", "2", 0o600, at=site)
        offload.tree.cache_clear()
        sending = offload.Sending("1", self.machine(), offload.Needs(["x"], site))
        self.assertEqual((sorted(p[len(site) + 1:] for p in sending.hidden), sending.lent), (["mine.txt", "out/.env"], set()), "what was made there may go there, as long as it is still that")

    def test_which_command_gets_our_input(self):
        gets = lambda *command: offload.Sending.reads_input(type("", (), {"command": command}))
        for command in ("cat -", "cat -; ls", "(cat - | wc)", "wc < /dev/stdin", "cat ->x"):
            self.assertTrue(gets(command), command)
        for command in ("ls -l", "echo a-b", "x --", "tee /dev/stdin.txt"):
            self.assertFalse(gets(command), command)
        self.assertTrue(gets("python3", "-", "x"))

    def test_changes_to_history(self):
        for command in ("git commit -m x", "cd a && git push", "git -C a -c x=y --no-pager fetch", "(git clone a b)", "npm test && git add ."):
            self.assertTrue(offload.GIT_WRITES.search(command), command)
        for command in ("git status", "git log --oneline", "git diff main", "npm run git-tag", "git -C a show"):
            self.assertFalse(offload.GIT_WRITES.search(command), command)

    def test_what_a_command_changed(self):
        for path in ("top/kept", "top/written", "top/locked/x", "top/dir/x", "lost/x", "swapped/x", "lone"):
            self.write(path, "1")
        roots, loose = [f"{self.at}/{name}" for name in ("top", "lost", "swapped", "lone")], self.write("loose/before.txt", "")
        before = offload.snapshot(roots)
        since = time.time()
        time.sleep(0.05)
        self.write("top/written", "2"), self.write("top/new/y", ""), self.write("loose/shot-1.png", ""), self.write("loose/.X1-lock", ""), self.write("loose/tmp.Xq3kd9TaBc", "")
        shutil.rmtree(f"{self.at}/top/dir"), shutil.rmtree(f"{self.at}/lost"), os.unlink(f"{self.at}/lone")
        shutil.rmtree(f"{self.at}/swapped"), os.symlink("top", f"{self.at}/swapped")
        os.chmod(f"{self.at}/top/locked", 0)
        self.addCleanup(os.chmod, f"{self.at}/top/locked", 0o755)
        got = offload.changes(before, roots, [os.path.dirname(loose)], since)
        self.assertEqual({k: sorted(p.replace(self.at, "") for p in v) for k, v in got.items()},
                         {"new": ["/loose/shot-1.png", "/top/new", "/top/new/y", "/top/written"], "deleted": ["/top/dir", "/top/dir/x"]}, "what went as a whole is never deleted")

    def test_where_the_other_machine_may_write(self):
        site, film = f"{self.home}/personal/site", self.write(".cache/scratch/try/film", "", at=self.home)
        os.symlink(f"{self.home}/.config", f"{site}/out")
        for name in ("offload-came.txt", "offload-ours.txt"):
            self.addCleanup(os.unlink, self.write(name, "", at="/tmp"))
        os.mkfifo(f"{self.home}/personal/pipe.log")
        good = [f"{site}/src/x.js", f"{site}/new/deep/y", "/tmp/offload-new.png", "/tmp/offload-came.txt", f"{self.home}/personal/new.csv", film, f"{site}/link"]
        bad = [f"{site}/../lib/x", f"{site}/out/x/y", f"{site}/.git/hooks/pre-commit", f"{site}/sub/.git/config", f"{self.home}/.ssh/authorized_keys",
               "/tmp/a/b.png", "/tmp/.x.png", f"{self.home}/.cache/scratch/try/z.js", "/etc/passwd", "relative", "", "//", f"{self.home}/x.txt", self.write("personal/CLAUDE.md", "", at=self.home),
               "/tmp/offload-ours.txt", "/tmp/offload.py", f"{self.home}/personal/new.js", *(f"{self.home}/personal/{name}" for name in ("CLAUDE.local.md", "package.json", "go.work", "opencode.json", "compose.yaml", "pipe.log")), f"{film}/x", f"{site}/link/x", f"{site}/link/deep/x", f"{site}/a\0etc"]  # (nothing below a file: it may come as a link)
        came = {"/tmp/offload-came.txt": (1, offload.state_of("/tmp/offload-came.txt"))}
        self.assertEqual(list(filter(offload.acceptable({*good, *bad}, {site, film}, ["/tmp", f"{self.home}/personal"], came), good + bad)), good)
        self.assertEqual([offload.acceptable(files, {site}, [], {})(site) for files in (set(), {site})], [True, False], "never a file where all of it was")

    def test_variables(self):
        for name, value in {"MY_TOKEN": "t", "AWS_SECRET_ACCESS_KEY": "s", "PLAIN": "p", "CLAUDE_X": "c", "GH_AUTH": "a", "AUTHOR": "me", "KEYS": "k", "DB": "pg://me:pw@db/x"}.items():
            os.environ[name] = value
            self.addCleanup(os.environ.pop, name)
        there, stay = offload.carried_env(["GH_AUTH"])
        self.assertEqual({k: there.get(k) for k in ("PLAIN", "GH_AUTH", "AUTHOR", "KEYS", "HOME", "CLAUDE_X", "MY_TOKEN")},
                         {"PLAIN": "p", "GH_AUTH": "a", "AUTHOR": "me", "KEYS": "k", "HOME": None, "CLAUDE_X": None, "MY_TOKEN": None})
        self.assertEqual({"MY_TOKEN", "AWS_SECRET_ACCESS_KEY", "DB"} - set(stay), set())

    def machine(self, name="", jobs=(), **more):
        m = offload.Machine("10.0.0.1", 1)
        m.name = m.host = name
        m.vitals = {"cores": 4, "idle": 3, "stolen": 0, "squeezed": 0, "memory": 8000, "waiting": 0, "jobs": [{"since": time.time() - age, "serves": serves} for age, serves in jobs], **more}
        return m

    def test_room(self):
        room = lambda here=False, **v: offload.has_room(self.machine(**v).vitals, here)
        self.assertTrue(room(stolen=90, idle=0, squeezed=99), "the first job only needs memory")
        self.assertFalse(room(memory=1000))
        self.assertTrue(room(jobs=[(60, False)]))
        self.assertEqual([room(jobs=[(age, False)], here=here) for age, here in ((8, False), (12, False), (2, True), (4, True))], [False, True, False, True], "one that has just started is not in the figures yet")
        self.assertFalse(room(jobs=[(60, False)], squeezed=40))
        self.assertTrue(room(jobs=[(60, False)], stolen=60, idle=0), "a provider may hold back half of it all day")
        self.assertFalse(room(jobs=[(60, False)] * 4))
        self.assertTrue(room(jobs=[(90, True)] * 4), "servers do not count once they are up")
        self.assertFalse(room(here=True, jobs=[(60, False)], stolen=20))

    def test_the_choice(self):
        site = f"{self.home}/personal/site"
        choose = lambda *found, paths=(), only=None: offload.choose(list(found), set(paths), only).name
        idle, busy, full = self.machine("idle"), self.machine("busy", idle=1), self.machine("full", jobs=[(60, False)], squeezed=60)
        self.assertEqual(choose(full, busy, idle), "idle")
        self.assertEqual(choose(full, busy, idle, only="busy"), "busy")
        self.assertEqual(choose(full), "full", "it waits there")
        offload.warmth({site}, "busy")
        self.assertEqual(choose(busy, idle, paths=[site]), "busy", "where the folder went before")
        with offload.registered("sent", {"id": "1", "since": 0, "on": "idle", "paths": [f"{site}/app", f"{self.home}/personal/lib/.git"]}):
            self.assertEqual(choose(busy, idle, paths=[site]), "idle", "never one folder on two machines at a time")
            self.assertEqual(choose(busy, idle, paths=[f"{self.home}/personal/lib/.git"]), "busy", "one is on its way to the other")

    def test_the_queue(self):
        self.set("vitals", lambda span=0: {**self.machine().vitals, "jobs": [{"since": 0, "serves": False}] * 9 * bool(offload.running("jobs"))})
        order = []

        def job(name):
            with offload.turn({"id": name, "serves": False}):
                order.append(name)
                time.sleep(0.3)
        threads = [threading.Thread(target=job, args=[str(i)]) for i in range(4)]
        for t in threads:
            t.start()
            time.sleep(0.05)
        [t.join() for t in threads]
        self.assertEqual(order, ["0", "1", "2", "3"], "first come, first served, one at a time")
        self.assertEqual(offload.running("jobs") + offload.running("waiting"), [])

    def test_a_register_forgets_the_dead(self):
        with offload.registered("jobs", {"id": "a", "since": 1}):
            self.write(".cache/offload/jobs/b", '{"id": "b", "since": 0}', at=self.home)
            self.assertEqual([j["id"] for j in offload.running("jobs")], ["a"])

    def test_cpu_of_what_nobody_waited_for(self):
        burn = "import os, time\nif os.fork() == 0:\n if os.fork() == 0:\n  while time.process_time() < 2: pass\n os._exit(0)\ntime.sleep(4)"
        run = "import offload, os, sys; print(offload.run(sys.argv[1:], '/', os.environ))"
        got = subprocess.run([sys.executable, "-Bc", run, sys.executable, "-c", burn], cwd=os.path.dirname(offload.__file__), capture_output=True, text=True, timeout=60)
        self.assertEqual(got.stdout, "(0, 2)\n", got.stderr)

    def test_who_tells_of_a_file(self):
        made, now = self.write("made", ""), time.time()
        for n, id_ in enumerate("abc", 1):
            result = self.write(f"{offload.STATE}/results/{id_}", json.dumps({"began": now, "new": {made: offload.state_of(made)}, "deleted": []}), at="/")
            os.utime(result, (now + n,) * 2)
        told = lambda *stopped: [id_ for id_ in "abc" if offload.outcome(id_, stopped)["new"]]
        self.assertEqual(told(), ["a"], "the one that ended first, and no other")
        self.assertEqual(told("a"), ["a", "b"], "it was stopped, so the next one tells of it, too")

    def test_old_copies_go(self):
        hours = {"5 days": 120, "a day": 24, "now": 0.1, "around": 120, "around/one just used": 0.1, "in use": 120, "in use/below": 120, "around a file in use": 120}
        offload.stamp([os.path.dirname(self.write(f"personal/{name}/x", "", at=self.home)) for name in hours] + [film := self.write("personal/film.mp4", "", at=self.home)])
        self.write(f"{offload.STATE}/copies/1.new", "", at="/")  # half written
        for path, ago in {**{f"{self.home}/personal/{name}": ago for name, ago in hours.items()}, film: 120}.items():
            os.utime(f"{offload.STATE}/copies/{offload.label(path)}", (time.time() - ago * 3600,) * 2)
        with offload.registered("jobs", {"id": "a", "since": 1, "paths": [f"{self.home}/personal/{p}" for p in ("in use", "around a file in use/x")]}):
            for free, gone in ((1 << 40, {"5 days"}), (1 << 30, {"5 days", "a day"})):  # (one used just now may still be read from)
                self.set("shutil", type("", (), {"rmtree": shutil.rmtree, "disk_usage": lambda _: type("", (), {"free": free})}))
                offload.tidy()
                self.assertEqual({n for n in hours if not os.path.exists(f"{self.home}/personal/{n}")}, gone)
        self.assertFalse(os.path.exists(film), "a file that went by itself, too")
        offload.stamp([f"{self.home}/personal/in use/below/x"], new=False)
        self.assertLess(time.time() - os.path.getmtime(f"{offload.STATE}/copies/{offload.label(f'{self.home}/personal/in use')}"), 60, "what is about to be used is not old")

    def test_what_was_replaced_goes_too(self):
        self.set("weigh", lambda folder: 1 << 30)
        for name, days in {"old": 4, "a": 1, "b": 0.5, "c": 0.1}.items():
            self.write(f"{offload.STATE}/pulled/{name}/x", "", at="/")
            os.utime(f"{offload.STATE}/pulled/{name}", (time.time() - days * 86400,) * 2)
        for kind in ("last", "unfinished"):
            self.write(f"{offload.STATE}/{kind}/note", "", at="/")
            os.utime(f"{offload.STATE}/{kind}/note", (time.time() - 5 * 86400,) * 2)
        offload.forget(f"{offload.STATE}/pulled/c")
        self.assertEqual(sorted(os.listdir(f"{offload.STATE}/pulled")), ["b", "c"], "the newest 2 GB")
        self.assertEqual([os.listdir(f"{offload.STATE}/{kind}") for kind in ("last", "unfinished")], [["note"], []], "what we know of a copy there outlives it")
        self.set("weigh", lambda folder: 3 << 30)
        offload.forget(f"{offload.STATE}/pulled/b")
        self.assertEqual(os.listdir(f"{offload.STATE}/pulled"), ["b"], "what was replaced just now stays, however large")


@unittest.skipUnless(LIVE, "set LIVE to the command")
class Live(Project):
    def popen(self, *words, env=None, cwd=None, **more):
        return subprocess.Popen([LIVE, *words], cwd=cwd or self.at, env={**os.environ, **(env or {})}, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                **{"stdin": subprocess.DEVNULL, **more})

    def off(self, *words, code=0, input=None, **more):
        p = self.popen(*words, **more, **({"stdin": subprocess.PIPE} if input is not None else {}))
        out, err = p.communicate(input, timeout=90)
        self.assertEqual(p.returncode, code, f"{words}: {out}{err}")
        self.assertNotIn("running it here instead", err)
        self.notes = err
        return out

    def begin(self, *words, **more):
        """Starts one, and waits until its command has said "begun"."""
        p = self.popen(*words, **more)
        self.assertEqual(p.stdout.readline(), "begun\n", p.poll() is not None and p.stderr.read())
        return p

    def end(self, p, input=None):
        out, self.notes = p.communicate(input, timeout=90)
        self.assertEqual(p.returncode, 0, self.notes)
        return out

    def test_output_and_code(self):
        self.assertEqual(self.off("echo out $OFFLOAD; echo err >&2; pwd; exit 7", code=7), f"out 1\n{self.at}\n")
        self.assertIn("err\n", self.notes)
        self.assertEqual(self.off("printf", "%s|", "a b", "$HOME", "*"), "a b|$HOME|*|")
        self.off("no-such-command-at-all", code=127)
        self.off("kill -9 $$", code=137)

    def test_files_go_and_come_back(self):
        self.write("sub/dir/b.txt", "b\n")
        self.write("run.sh", "#!/bin/sh\necho ran\n", 0o755)
        self.write(".git/unreadable", "", 0)
        os.symlink("a.txt", f"{self.at}/link")
        before = os.stat(f"{self.at}/a.txt").st_ctime_ns
        self.assertEqual(self.off("cat a.txt sub/dir/b.txt link; ./run.sh; git status --porcelain | wc -l"), "one\nb\none\nran\n4\n")
        self.assertEqual(os.stat(f"{self.at}/a.txt").st_ctime_ns, before, "an untouched file was written again")
        self.off("""echo two > a.txt; rm -r sub; mkdir -p new/deep/empty; echo x > 'new/deep/a b'; echo y > $'new/line\\nbreak'
                    ln -s ../a.txt new/link; echo '#!/bin/sh' > new/tool; chmod 755 new/tool""")
        self.assertEqual((self.read("a.txt"), self.read("new/deep/a b"), self.read("new/line\nbreak")), ("two\n", "x\n", "y\n"))
        self.assertFalse(os.path.exists(f"{self.at}/sub"))
        self.assertTrue(os.path.isdir(f"{self.at}/new/deep/empty"))
        self.assertEqual(os.readlink(f"{self.at}/new/link"), "../a.txt")
        self.assertTrue(os.access(f"{self.at}/new/tool", os.X_OK))
        shutil.rmtree(f"{self.at}/new")
        self.write("a.txt", "3\n")
        self.assertEqual(self.off("cat a.txt; ls; touch -r a.txt /tmp/.time; echo 4 > a.txt; touch -r /tmp/.time a.txt"), "3\na.txt\nlink\nrun.sh\n", "what went here must go there")
        self.assertEqual(self.read("a.txt"), "4\n", "as long and as old as before")
        self.off("echo 5 > a.txt; echo 6 > locked; chmod 0 locked")
        self.assertIn("could not be read", self.notes)
        self.assertEqual(self.read("a.txt"), "5\n", "the others come back all the same")

    def test_another_file_as_long_and_as_old(self):
        for beside in (None, "sleep 8"):
            other = beside and self.begin("--on", "red", f"echo begun; {beside}")
            for text in ("one\n", "two\n"):
                self.write("alike", text)
                os.utime(f"{self.at}/alike", (0, 0))
                self.assertEqual(self.off("--on", "red", "cat alike"), text)
        self.end(other)

    def test_dependencies_stay_there(self):
        self.off("mkdir -p node_modules/x lib/.venv && echo 1 > node_modules/x/i.js && echo 2 > lib/.venv/v && echo 3 > lib/kept")
        self.assertEqual(sorted(os.listdir(self.at)), [".git", "a.txt", "lib"])
        self.assertEqual(os.listdir(f"{self.at}/lib"), ["kept"])
        self.assertIn("stays on", self.notes)
        self.assertEqual(self.off("cat node_modules/x/i.js lib/.venv/v"), "1\n2\n", "warm for the next run")

    def test_dependencies_we_have_go_along(self):
        self.write("node_modules/x/.env", "a package may have one\n")
        self.off("cat node_modules/x/.env; echo 2 > node_modules/x/built")
        self.assertEqual(self.read("node_modules/x/built"), "2\n")

    def test_secrets_stay_here(self):
        self.write(".env", "S=1\n"), self.write("deep/tls.key", "k\n"), self.write(".env.example", "S=\n"), self.write(".npmrc", "in git\n")
        subprocess.run(["git", "-C", self.at, "add", ".npmrc"], check=True)
        for _ in range(2):
            self.assertEqual(self.off("ls -A . deep; echo ${MY_TOKEN:-none} $PLAIN", env={"MY_TOKEN": "t", "PLAIN": "p"}), ".:\n.env.example\n.git\n.npmrc\na.txt\ndeep\n\ndeep:\nnone p\n")
            self.assertRegex(self.notes, r"stayed here.*\.env.*MY_TOKEN|stayed here.*tls.key.*MY_TOKEN", "said every time")
        self.off("cp .env.example .env; cat .env")
        self.assertEqual(self.read(".env"), "S=1\n", "another file of the same name")
        self.write("out/prod.env/db", "S=1\n"), self.write("out/mine", "m\n", 0o600)
        self.write("app/.git/HEAD", "")
        beside = self.begin("echo begun; sleep 5", cwd=f"{self.at}/app")  # (then only what is new goes, name by name)
        self.assertEqual(self.off("find out -type f; find . -name tls.key"), "")
        self.end(beside)
        self.assertEqual(self.off("find out -type f"), "")
        self.assertEqual(self.off("--with", "out", "find out -type f; cat out/mine"), "out/mine\nm\n", "whoever names a folder wants what is private in it")
        self.assertEqual(self.off("--with", "MY_TOKEN", "echo $MY_TOKEN", env={"MY_TOKEN": "t"}), "t\n")
        self.write("mine.template", "S=1\n", 0o600)
        self.off("cat mine.template", code=1)
        self.write("chart/templates/secrets.yaml", ""), self.write("chart/secrets.yaml", "S=1\n"), self.write("my/templates/secrets.yaml", "S=1\n", 0o600)
        self.assertEqual(self.off("find chart my -type f"), "chart/templates/secrets.yaml\n", "what a chart makes one with is none")

    def test_a_secret_that_was_asked_for(self):
        stop = f"/tmp/.stop-{os.path.basename(self.at)}"
        self.addCleanup(offload.remove, stop)
        self.write(".env", "S=1\n"), self.write("mine", "1\n", 0o600), self.write("certs.key/one", ""), self.write("certs.key/two.pem", "")
        beside = self.begin(f"echo begun; until [ -e {stop} ]; do sleep 0.2; done")  # (so that nothing goes from there only because the copy is made the same again)
        first = self.begin("--with", ".env", "echo begun; sleep 16; cat .env")  # (the next one starts 10 s after this one)
        self.assertEqual(self.off("--with", ".env", "--with", "mine", "cat .env mine; echo S=2 > .env; echo 2 > mine"), "S=1\n1\n")
        self.assertEqual((self.read(".env"), self.read("mine"), self.end(first)), ("S=2\n", "2\n", "S=2\n"), "changed here, and for the other one that has it")
        self.assertEqual(self.off("ls -A"), ".git\na.txt\n", "and gone from there")
        first = self.begin("--with", ".env", "echo S=3 > .env; echo begun; sleep 16")
        self.assertEqual((self.off("--with", ".env", "cat .env"), self.end(first), self.read(".env")), ("S=3\n", "", "S=3\n"), "ours does not take the place of what the first one has made of it")
        self.assertEqual((self.off("--with", ".env", "rm .env"), self.read(".env")), ("", "S=3\n"), "nothing there deletes one of these")
        for after in (0.7, 1.4, 2.8):
            p = self.popen("--with", ".env", "sleep 60")
            time.sleep(after)
            p.terminate()
            p.communicate(timeout=30)
            self.assertEqual(self.off("ls -A"), ".git\na.txt\n", f"stopped after {after} s")
        self.assertEqual(self.off("--with", "certs.key", "ls certs.key"), "one\ntwo.pem\n", "a secret folder, with all that is in it")
        self.assertEqual(self.off(f"touch {stop}; find . -path './certs.key/*'"), "")
        self.end(beside)
        self.assertEqual((sorted(os.listdir(self.at)), self.read(".env")), ([".env", ".git", "a.txt", "certs.key", "mine"], "S=3\n"), "and still here")

    def test_a_secret_that_git_keeps(self):
        self.write("test/tls.key", "")
        subprocess.run(["git", "-C", self.at, "add", "."], check=True)
        first = self.begin("echo begun; sleep 16")
        for asks in (["--with", "test/tls.key"], []):
            self.assertEqual(self.off(*asks, "ls test"), "tls.key\n", "it was never lent")
        self.end(first)
        self.assertEqual(self.read("test/tls.key"), "")

    def test_a_result_that_only_we_may_read(self):
        for i in "12":
            self.off(f"new=$(mktemp); echo {i} > $new; mv $new made.json")
            self.assertEqual(self.read("made.json"), f"{i}\n")
        self.write("made.json", "mine\n", 0o600)
        self.assertEqual(self.off("ls; new=$(mktemp); echo 3 > $new; mv $new made.json"), "a.txt\n")
        self.assertIn("yours were kept", self.notes)
        self.assertEqual(self.read("made.json"), "mine\n")

    def test_what_must_stay_comes_in_while_we_wait(self):
        with offload.registered("moving", {"id": "other", "since": 0, "paths": [self.at]}):
            p = self.popen("ls; echo ${OFFLOAD_NAME:-here}")
            while len(offload.running("moving")) < 2:
                time.sleep(0.1)
            self.write("clone/.git/config", f'[remote "origin"]\n\turl = {offload.HOME}/work/thing\n')
        self.assertEqual(self.end(p), "a.txt\nclone\nhere\n")

    def test_input(self):
        big = "x" * 300_000 + "\n"
        self.assertEqual(self.off("cat - | wc -c", input=big), f"{len(big)}\n")
        slow = self.begin("echo begun; cat -", stdin=subprocess.PIPE)  # (it starts before anything has been typed)
        self.assertEqual(self.end(slow, "typed\n"), "typed\n")
        loop = f'while read -r x; do "{LIVE}" "echo got $x"; done'
        got = subprocess.run(["bash", "-c", loop], input="1\n2\n", cwd=self.at, capture_output=True, text=True, timeout=90)
        self.assertEqual(got.stdout, "got 1\ngot 2\n", "a loop's list is not ours to read")

    def test_a_script_as_input(self):
        self.assertEqual(self.off("-", input="cat a.txt\necho \"it's $((1 + 1))\" 'fine'\n"), "one\nit's 2 fine\n")
        self.assertEqual(self.off("wc -l", input="1\n"), "0\n")
        self.assertIn("input stayed here", self.notes)

    def test_from_a_folder_too_broad_to_send(self):
        self.assertEqual(self.off(f"pwd; cat {self.at}/a.txt; cat {os.path.basename(self.at)}/a.txt; echo 2 > {self.at}/new", cwd="/tmp"), "/tmp\none\none\n")
        self.assertEqual(self.read("new"), "2\n")

    def test_what_must_not_leave_runs_here(self):
        for place in ("work/secret-project", ".private"):
            os.makedirs(folder := f"{offload.HOME}/{place}", exist_ok=True)
            self.assertEqual(self.off("echo ${OFFLOAD_NAME:-here}", cwd=folder), "here\n")
            self.assertIn("must not leave", self.notes)
            self.assertEqual(self.off(f"ls -d {folder} && echo ${{OFFLOAD_NAME:-here}}"), f"{folder}\nhere\n")
            self.assertEqual(self.off("--on", "red", "echo ran", cwd=folder, code=1), "", "there, or not at all")
            self.assertIn("must not leave", self.notes)

    def test_side_by_side_on_two_machines(self):
        other = tempfile.mkdtemp(prefix="offload-other-", dir="/tmp")
        self.addCleanup(shutil.rmtree, other, True)
        jobs = [self.popen("sleep 4; echo $OFFLOAD_NAME", cwd=at) for at in (self.at, other)]
        self.assertEqual(sorted(p.communicate(timeout=60)[0] for p in jobs), ["blue\n", "red\n"])

    def test_other_folders_named(self):
        other = tempfile.mkdtemp(prefix="offload-other-", dir="/tmp")
        self.addCleanup(shutil.rmtree, other, True)
        for name, text in {"s.mjs": f"import {{ v }} from './v.mjs'\nimport fs from 'node:fs'\nfs.writeFileSync('{other}/out/r.txt', v)\n", "v.mjs": "export const v = 'made'\n", "unrelated": "n"}.items():
            with open(f"{other}/{name}", "w") as f:
                f.write(text)
        os.mkdir(f"{other}/out")
        self.off(f"node {other}/s.mjs; cd /tmp; ls {os.path.basename(other)} > {self.at}/names.txt")
        self.assertEqual(offload.read(f"{other}/out/r.txt"), "made")
        self.assertEqual(self.read("names.txt"), "out\ns.mjs\nunrelated\nv.mjs\n")

    def test_files_made_elsewhere(self):
        out = f"{self.at}-out"
        self.addCleanup(shutil.rmtree, out, True)
        self.off(f"mkdir -p {out}/deep; echo 1 > {out}/deep/a; echo 1 > {out}/b")
        self.assertEqual((self.read(f"{out}/deep/a"), self.read(f"{out}/b")), ("1\n", "1\n"))
        shutil.rmtree(out)
        self.off("--with", f"{out}/deep", f"D={out[:-4]}; mkdir -p $D-out; ls -A $D-out; echo 2 > $D-out/c")
        self.assertEqual(os.listdir(out), ["c"], "what we removed here is gone there")
        with open(self.write("film", "", at=out), "w") as f:
            f.truncate(offload.LARGE)
        self.off(f"cd /tmp; for i in 1 2; do echo $i > $(printf {out}/frame-%03d.txt $i); done")
        self.assertEqual(self.read(f"{out}/frame-002.txt"), "2\n", "next to one too large to go")
        broad = tempfile.mkdtemp(prefix="offload-test-", dir=offload.HOME)
        self.addCleanup(shutil.rmtree, broad, True)
        name = os.path.basename(self.at)
        self.off(f"for i in 1 2; do echo $i > /tmp/$(basename {self.at})-$i.txt; done; echo 3 > {name}.txt", cwd=broad)
        for path, text in {f"{self.at}-1.txt": "1\n", f"{self.at}-2.txt": "2\n", f"{broad}/{name}.txt": "3\n"}.items():
            self.addCleanup(os.unlink, path)
            self.assertEqual(self.read(path), text, "a name we could not foresee")

    def test_two_in_one_folder(self):
        self.write("node_modules/x/i.js", "1\n"), self.write("app/.git/HEAD", ""), self.write("app/old", "")
        first = self.begin("echo made > new; echo changed > a.txt; echo 2 > node_modules/x/i.js; echo 3 > app/deep; echo begun; sleep 20; cat new a.txt node_modules/x/i.js app/deep; echo first > both")
        self.assertEqual(self.off("cat new; echo second > both; rm -f app/old"), "made\n")
        self.assertEqual(self.read("both"), "second\n")
        self.assertEqual(self.off("ls", cwd=f"{self.at}/app"), "deep\n", "one inside the other is the same folder too")
        self.assertEqual(self.end(first), "made\nchanged\n2\n3\n", "the others left its files alone")
        self.assertNotIn("yours were kept", self.notes)
        self.assertEqual([self.read(f) for f in ("new", "a.txt", "node_modules/x/i.js", "app/deep", "both")], ["made\n", "changed\n", "2\n", "3\n", "first\n"])

    def test_what_we_do_here_while_one_runs(self):
        for name in ("old", "older/x", "before", "deleted there", "app/.git/HEAD"):
            self.write(name, "")
        stop = f"/tmp/.stop-{os.path.basename(self.at)}"
        self.addCleanup(offload.remove, stop)
        first = self.begin(f"rm 'deleted there'; echo > passing; echo begun; until [ -e {stop} ]; do sleep 0.2; done; rm passing; echo x > app/new; ls")
        os.unlink(f"{self.at}/old"), shutil.rmtree(f"{self.at}/older"), os.rename(f"{self.at}/before", f"{self.at}/after"), self.write("draft", "")
        self.assertEqual(self.off("ls; echo > made; echo > result; echo > passing"), "a.txt\nafter\napp\ndraft\npassing\n")
        os.unlink(f"{self.at}/draft"), os.unlink(f"{self.at}/result")
        second = self.begin("echo begun; ls; sleep 2; echo theirs > both")
        self.write("both", "mine\n")
        self.assertEqual(self.end(second), "a.txt\nafter\napp\nmade\npassing\n", "what we have made of its results holds, too")
        self.assertEqual(self.read("both"), "mine\n")
        os.unlink(f"{self.at}/both")
        self.assertEqual(self.off("ls"), "a.txt\nafter\napp\nmade\npassing\n", "nor is there anything left of what gave way to ours")
        self.write("app/draft", "")
        self.off(f"echo > result; touch {stop}", cwd=f"{self.at}/app")
        shutil.rmtree(f"{self.at}/app")
        self.assertEqual(self.end(first), "a.txt\nafter\napp\nmade\n")
        self.assertEqual((sorted(os.listdir(self.at)), os.listdir(f"{self.at}/app")), ([".git", "a.txt", "after", "app", "made"], ["new"]), "nothing we have deleted comes back")
        self.assertNotIn("yours were kept", self.notes)

    def test_what_a_stopped_one_has_done(self):
        stop = f"/tmp/.stop-{os.path.basename(self.at)}"
        self.addCleanup(offload.remove, stop)
        server = self.begin(f"echo begun; echo > made; until [ -e {stop} ]; do sleep 0.2; done")
        for sig in (signal.SIGTERM, signal.SIGKILL):
            self.write("b.txt", "as here\n"), self.write("c.txt", "")
            p = self.begin("echo half done > b.txt; rm c.txt; echo > d.txt; echo begun; sleep 60")
            p.send_signal(sig)
            p.communicate(timeout=30)
            self.assertEqual(self.off("cat b.txt; ls"), "half done\na.txt\nb.txt\nd.txt\nmade\n", "as it would be here")
            self.assertEqual((self.read("b.txt"), sorted(os.listdir(self.at))), ("half done\n", [".git", "a.txt", "b.txt", "d.txt"]), "and so it is")
            os.unlink(f"{self.at}/d.txt")
        self.off(f"touch {stop}")
        self.end(server)
        self.assertEqual(sorted(os.listdir(self.at)), [".git", "a.txt", "b.txt", "made"], "nothing we have deleted comes back")
        p = self.begin("echo half done > a.txt; echo begun; sleep 60")
        p.terminate(), p.communicate(timeout=30)
        self.assertEqual(self.off("cat a.txt"), "one\n", "with nobody else at work it is undone")

    def test_anothers_temporary_files(self):
        first = self.begin("echo begun; end=$((SECONDS + 18)); while [ $SECONDS -lt $end ]; do rm -f tmp*; done")
        self.off("for i in $(seq 3000); do echo > tmp$i; done; echo x > r")
        self.assertEqual(self.read("r"), "x\n")
        self.end(first)

    def test_what_gives_way_is_kept(self):
        self.write("dir/b.txt", "b\n"), self.write("was-a-file", ""), self.write("was-a-folder/x", "")
        self.off("echo 2 > a.txt; rm -r dir was-a-file was-a-folder; mkdir was-a-file; echo 1 > was-a-file/y; echo 1 > was-a-folder")
        self.assertIn("deleted here", self.notes)
        self.assertEqual((self.read("was-a-file/y"), self.read("was-a-folder"), os.path.exists(f"{self.at}/dir")), ("1\n", "1\n", False))
        if os.path.isdir(f"{offload.STATE}/pulled"):  # (unless this is a test with a state of its own)
            self.assertEqual([offload.read(p) for name in ("a.txt", "dir/b.txt", "was-a-folder/x") for p in glob.glob(f"{offload.STATE}/pulled/*{self.at}/{name}")], ["one\n", "b\n", ""])

    def test_a_folder_with_something_of_ours_in_it(self):
        self.write("one/x", ""), self.write("two/x", ""), self.write("two/.env", "S=1\n"), self.write("three/x", "")
        os.symlink("one", f"{self.at}/link")
        p = self.begin("rm -r one two three link; echo 1 | tee one two > three; mkdir -p link/deep; echo 2 > link/deep/y; echo begun; sleep 2")
        self.write("one/fresh", "mine\n")
        self.end(p)
        self.assertEqual((sorted(os.listdir(f"{self.at}/one")), sorted(os.listdir(f"{self.at}/two")), self.read("three")), (["fresh", "x"], [".env", "x"], "1\n"))
        self.assertRegex(self.notes, "yours were kept.*/one,.*/two")
        self.assertEqual((os.path.islink(f"{self.at}/link"), self.read("link/deep/y")), (False, "2\n"), "a folder in the place of a link")

    def test_a_result_of_the_same_name(self):
        path = f"{self.at}-loose.txt"
        self.addCleanup(offload.remove, path)
        name = os.path.basename(path)[:-4]
        for i in "12":
            self.off(f"echo {i} > /tmp/$(printf {name}).txt")
            self.assertEqual(self.read(path), f"{i}\n", "it came from there")
        self.write(path, "mine\n", at="/")
        self.off(f"echo 3 > /tmp/$(printf {name}).txt")
        self.assertEqual(self.read(path), "mine\n")
        self.assertIn("left on", self.notes)

    def test_a_port(self):
        self.write("index.html", "hello")
        with socket_free() as port:
            pass
        p = self.popen("--port", str(port), f"python3 -m http.server --bind 127.0.0.1 {port}")
        for _ in range(60):
            try:
                self.assertEqual(urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5).read(), b"hello")
                break
            except OSError:
                time.sleep(0.5)
        else:
            self.fail("the port never answered")
        p.terminate()
        p.communicate(timeout=30)
        self.assertEqual(self.off(f"sleep 3; pgrep -f 'http.server --bind 127.0.0.1 {port}' | wc -l"), "1\n", "the server went on without us")  # (1: this very shell)

    def test_leftovers_end(self):
        self.off("nohup sleep 987 > /dev/null 2>&1 & (setsid sleep 986 &) 2>/dev/null; python3 -c 'import os,time\nif os.fork() == 0:\n os.setsid()\n if os.fork() == 0: time.sleep(985)\n os._exit(0)'; true")
        self.assertEqual(self.off("pgrep -x sleep -a | grep -c 98[567]; pgrep -f 'time.slee[p](985)' | wc -l", code=0), "0\n0\n")

    def test_side_by_side(self):
        jobs = [self.popen(f"cat a.txt > got{i}; sleep 14; echo {i} > r{i}; date +%s") for i in range(3)]
        ends = [p.communicate(timeout=90) for p in jobs]
        self.assertEqual([p.returncode for p in jobs], [0, 0, 0], ends)
        self.assertEqual([self.read(f"r{i}") + self.read(f"got{i}") for i in range(3)], [f"{i}\none\n" for i in range(3)])

    def test_edits_here_win(self):
        p = self.popen("sleep 4; echo theirs > a.txt; echo theirs > b.txt")
        time.sleep(3.5)
        self.write("a.txt", "mine\n")
        _, notes = p.communicate(timeout=60)
        self.assertEqual((self.read("a.txt"), self.read("b.txt")), ("mine\n", "theirs\n"))
        self.assertIn("yours were kept", notes)

    def test_stopping_us_stops_it(self):
        for sig in (signal.SIGTERM, signal.SIGKILL):
            p = self.popen("exec -a offload-stop-test sleep 300")
            time.sleep(5)
            p.send_signal(sig)
            p.communicate(timeout=30)
            self.assertEqual(self.off("sleep 3; pgrep -f 'offload-stop-tes[t]' | wc -l"), "0\n", sig)

    def test_the_machine_goes_away(self):
        self.off("echo x > b.txt; kill -9 $PPID; sleep 1", code=offload.LOST)
        self.assertIn("nothing came back", self.notes)
        self.assertEqual(sorted(os.listdir(self.at)), [".git", "a.txt"])

    def test_running_here(self):
        p = self.popen("--on", "here", "echo ${OFFLOAD_NAME:-here}; echo x > b.txt; (sleep 300 &); exec sleep 300")
        time.sleep(3)
        p.terminate()
        self.assertEqual(p.communicate(timeout=30)[0], "here\n")
        self.assertEqual(p.returncode, 143)
        left = subprocess.run(["ps", "-C", "sleep", "-o", "stat="], capture_output=True, text=True).stdout.split()
        self.assertEqual([state for state in left if state[0] != "Z"], [], "something was left running")

    def test_git_stays_here(self):
        p = self.popen("npm test && git commit -am x")
        self.assertIn("git", p.communicate(timeout=30)[1])
        self.assertEqual(p.returncode, 1)


def socket_free():
    from contextlib import contextmanager
    import socket

    @contextmanager
    def free():
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            yield s.getsockname()[1]
    return free()


if __name__ == "__main__":
    unittest.main()
