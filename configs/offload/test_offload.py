#!/usr/bin/env python3
"""python3 test_offload.py                the parts, by themselves
   LIVE=offload python3 test_offload.py   also that command as a whole, with the machines it is set up with"""
import json, os, shutil, signal, subprocess, sys, tempfile, threading, time, unittest, urllib.request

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
        return offload.read(f"{self.at}/{name}")


class Parts(Project):
    def setUp(self):
        super().setUp()
        home = tempfile.mkdtemp(prefix="offload-test-", dir="/var/tmp")
        self.addCleanup(shutil.rmtree, home, True)
        self.set("HOME", home)
        self.set("STATE", f"{home}/.cache/offload")
        self.set("config", lambda: {"keepHere": ["~/work"], "workers": ""})
        self.set("IN_THE_IMAGE", (f"{home}/.nix-profile",))
        os.environ["HOME"] = home
        for path in ("personal/site/.git/HEAD", "personal/site/src/x.js", "personal/lib/node_modules/@a/b/i.js", "personal/lib/node_modules/c/i.js", "personal/lib/node_modules/d/i.js",
                     "work/thing/x.py", ".config/x/y", ".cache/scratch/try/run.py", ".nix-profile/bin/chrome"):
            self.write(path, "", at=home)
        self.write("personal/lib/node_modules/@a/b/package.json", '{"dependencies": {"c": "1", "not-there": "1"}}', at=home)
        self.home = home

    def set(self, name, value):
        self.addCleanup(setattr, offload, name, getattr(offload, name))
        setattr(offload, name, value)

    def needs(self, command, cwd="personal/site", extra=()):
        n = offload.Needs([command], f"{self.home}/{cwd}".rstrip("/"), extra)
        return {k: sorted(p.replace(self.home, "~") for p in getattr(n, k)) for k in ("folders", "files", "outputs", "private")}

    def test_what_a_command_needs(self):
        site = {"folders": ["~/personal/site"], "files": [], "outputs": [], "private": []}
        self.assertEqual(self.needs("npm test", "personal/site/src"), site, "the whole repository goes, from anywhere in it")
        self.assertEqual(self.needs("node ~/.cache/scratch/try/run.py; ls $HOME/.nix-profile/bin/chrome /usr/bin")["folders"], ["~/.cache/scratch/try", "~/personal/site"])
        self.assertEqual(self.needs("node -e 'require(\"~/personal/lib/node_modules/@a/b\")'")["folders"],
                         ["~/personal/lib/node_modules/@a/b", "~/personal/lib/node_modules/c", "~/personal/site"], "one package, and what that one needs")
        self.assertEqual(self.needs("cp x ~/personal/site/new/y ~/.cache/scratch/try2/out")["outputs"], ["~/.cache/scratch/try2/out"])
        self.set("LARGE", 100)
        self.write(".cache/scratch/try/film", "x" * 200, at=self.home)
        self.assertEqual(self.needs("node ~/.cache/scratch/try/run.py")["files"], ["~/.cache/scratch/try/run.py"], "only the script itself, from a large folder")
        self.assertEqual(self.needs("ls site/src lib", "personal"), {"folders": ["~/personal/lib", "~/personal/site"], "files": [], "outputs": [], "private": []}, "not all of ~/personal")

    def test_what_must_not_leave(self):
        self.assertEqual(self.needs("ls", "work/thing")["private"], ["~/work/thing"])
        self.assertEqual(self.needs("ls", ".config/x")["private"], ["~/.config/x"])
        for command in ("cat ~/.config/x/y", "ls ~/work/thing", "du -sh ~/personal", "find ~/personal/../.config"):
            self.assertTrue(self.needs(command)["private"], command)
        self.assertEqual(self.needs("ls", extra=["~/work/thing/x.py"])["private"], ["~/work/thing/x.py"])
        self.assertEqual([n for n in (".env", ".env.local", ".env.example", "x.pem", "x.pub", "a.key", "keys.js", "id_rsa", "id_rsa.pub", "env") if offload.is_secret(n)],
                         [".env", ".env.local", "x.pem", "a.key", "id_rsa"])

    def test_variables(self):
        for name, value in {"MY_TOKEN": "t", "AWS_SECRET_ACCESS_KEY": "s", "PLAIN": "p", "CLAUDE_X": "c", "GH_AUTH": "a", "AUTHOR": "me", "KEYS": "k"}.items():
            os.environ[name] = value
            self.addCleanup(os.environ.pop, name)
        there, stay = offload.carried_env(["GH_AUTH"])
        self.assertEqual({k: there.get(k) for k in ("PLAIN", "GH_AUTH", "AUTHOR", "KEYS", "HOME", "CLAUDE_X", "MY_TOKEN")},
                         {"PLAIN": "p", "GH_AUTH": "a", "AUTHOR": "me", "KEYS": "k", "HOME": None, "CLAUDE_X": None, "MY_TOKEN": None})
        self.assertEqual({"MY_TOKEN", "AWS_SECRET_ACCESS_KEY"} - set(stay), set())

    def machine(self, name="", jobs=(), **more):
        m = offload.Machine("10.0.0.1", 1)
        m.name = name
        m.vitals = {"cores": 4, "idle": 3, "stolen": 0, "squeezed": 0, "memory": 8000, "waiting": 0, "jobs": [{"since": time.time() - age, "serves": serves} for age, serves in jobs], **more}
        return m

    def test_room(self):
        room = lambda here=False, **v: offload.has_room(self.machine(**v).vitals, here)
        self.assertTrue(room(stolen=90, idle=0, squeezed=99), "the first job only needs memory")
        self.assertFalse(room(memory=1000))
        self.assertTrue(room(jobs=[(60, False)]))
        self.assertFalse(room(jobs=[(1, False)]), "one that has just started is not in the figures yet")
        self.assertFalse(room(jobs=[(60, False)], stolen=60))
        self.assertFalse(room(jobs=[(60, False)] * 4))
        self.assertTrue(room(jobs=[(90, True)] * 4), "servers do not count once they are up")
        self.assertFalse(room(here=True, jobs=[(60, False)], stolen=20))

    def test_the_choice(self):
        choose = lambda *found, folders=frozenset(), only=None: getattr(offload.choose(list(found), set(folders), only), "name", None)
        self.set("vitals", lambda span=0: self.machine(stolen=60).vitals)
        idle, busy, full = self.machine("idle"), self.machine("busy", idle=1), self.machine("full", jobs=[(60, False)], stolen=60)
        self.assertEqual(choose(full, busy, idle), "idle")
        self.assertEqual(choose(full, busy, idle, only="busy"), "busy")
        self.assertIsNone(choose())
        self.assertIsNone(choose(idle, only="here"))
        self.assertEqual(choose(full), "full", "it waits there: this machine has no quiet moment")
        self.set("vitals", lambda span=0: self.machine().vitals)
        self.assertIsNone(choose(full), "and now it has")
        offload.warmth({f"{self.home}/personal/site"}, "busy")
        self.assertEqual(choose(busy, idle, folders=[f"{self.home}/personal/site"]), "busy", "where the folder went before")
        with offload.registered("sent", {"id": "1", "since": 0, "on": "idle", "folders": [f"{self.home}/personal/site"]}):
            self.assertEqual(choose(busy, idle, folders=[f"{self.home}/personal/site"]), "idle", "never one folder on two machines at a time")
            self.assertEqual(choose(busy, idle), "busy", "one is on its way to the other")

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

    def test_old_copies_go(self):
        hours = {"5 days": 120, "a day": 24, "now": 0.1}
        for name, ago in hours.items():
            folder = os.path.dirname(self.write(f"personal/{name}/x", "", at=self.home))
            offload.stamp([folder])
            os.utime(f"{offload.STATE}/copies/{offload.quote(folder, safe='')}", (time.time() - ago * 3600,) * 2)
        for free, left in ((1 << 40, ["a day", "now"]), (1 << 30, ["now"])):  # (one used just now may still be read from)
            self.set("shutil", type("", (), {"rmtree": shutil.rmtree, "disk_usage": lambda _: type("", (), {"free": free})}))
            offload.tidy()
            self.assertEqual([n for n in hours if os.path.exists(f"{self.home}/personal/{n}")], left)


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

    def test_output_and_code(self):
        self.assertEqual(self.off("echo out $OFFLOAD; echo err >&2; pwd; exit 7", code=7), f"out 1\n{self.at}\n")
        self.assertIn("err\n", self.notes)
        self.assertEqual(self.off("printf", "%s|", "a b", "$HOME", "*"), "a b|$HOME|*|")
        self.off("no-such-command-at-all", code=127)
        self.off("kill -9 $$", code=137)

    def test_files_go_and_come_back(self):
        self.write("sub/dir/b.txt", "b\n")
        self.write("run.sh", "#!/bin/sh\necho ran\n", 0o755)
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
        self.assertEqual(self.off("cat a.txt; ls"), "3\na.txt\nlink\nrun.sh\n", "what went here must go there")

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
        self.write(".env", "S=1\n"), self.write("deep/tls.key", "k\n"), self.write(".env.example", "S=\n")
        self.assertEqual(self.off("ls -A . deep; echo ${MY_TOKEN:-none} $PLAIN", env={"MY_TOKEN": "t", "PLAIN": "p"}), ".:\n.env.example\n.git\na.txt\ndeep\n\ndeep:\nnone p\n")
        self.assertIn(".env", self.notes)
        self.assertEqual(self.off("--with", ".env", "cat .env"), "S=1\n")
        self.assertEqual(self.read(".env"), "S=1\n", "and is still here")
        self.assertEqual(self.off("ls -A"), ".env.example\n.git\na.txt\ndeep\n", "and gone from there")
        self.assertEqual(self.off("--with", "MY_TOKEN", "echo $MY_TOKEN", env={"MY_TOKEN": "t"}), "t\n")

    def test_input(self):
        big = "x" * 300_000 + "\n"
        self.assertEqual(self.off("cat - | wc -c", input=big), f"{len(big)}\n")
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
        jobs = [self.popen(f"cat a.txt > got{i}; sleep 7; echo {i} > r{i}; date +%s") for i in range(3)]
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
