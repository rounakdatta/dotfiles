// node --test configs/paseo/plugins/agent-context/test/*.test.ts
import { test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, mkdirSync, realpathSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { instructionFilesFor, instructionsText, pathsIn } from "../server/instructions.ts";

const scratch = () => realpathSync(mkdtempSync(path.join(tmpdir(), "agent-context-instr-")));
const put = (file: string, text: string) => {
  mkdirSync(path.dirname(file), { recursive: true });
  writeFileSync(file, text);
};

test("pathsIn finds patch targets and slashed words, resolved against the call's directory", () => {
  const patch = "*** Begin Patch\n*** Update File: repo/src/a.ts\n@@\n-x\n+y\n*** Add File: /abs/new.md\n*** Move to: repo/src/b.ts\n*** End Patch";
  assert.deepEqual(pathsIn(patch, "/w").sort(), ["/abs/new.md", "/w/repo/src/a.ts", "/w/repo/src/b.ts"].sort());
  const cmd = { cmd: "cd byoc && sed -n 1,20p docs/setup.md | rg 'x' ../other/y.txt; cat ./plain", workdir: "/w" };
  const found = pathsIn(cmd, "/w");
  for (const expected of ["/w/byoc", "/w/byoc/docs/setup.md", "/other/y.txt", "/w/plain"]) assert.ok(found.includes(expected), expected);
  assert.ok(!found.includes("/w/sed") && !found.includes("/w/rg"), "a bare word without a slash is not a path");
  assert.ok(pathsIn({ cmd: "ls -la byoc/ src" }, "/w").includes("/w/byoc"), "a directory named with a trailing slash");
  assert.deepEqual(pathsIn(["bash", "-lc", "cat ~/work/x/y"], "/w"), [path.join(process.env.HOME ?? "", "work/x/y")]);
});

test("instructionFilesFor: below the root only, nearest first, each file once", async () => {
  const root = scratch();
  put(path.join(root, "CLAUDE.md"), "root: Codex read this one itself");
  put(path.join(root, "repo/CLAUDE.md"), "repo rules");
  symlinkSync("CLAUDE.md", path.join(root, "repo/AGENTS.md"));
  put(path.join(root, "repo/sub/.claude/CLAUDE.md"), "sub rules");
  put(path.join(root, "repo/sub/file.ts"), "");
  put(path.join(root, "other/AGENTS.md"), "other rules");
  assert.deepEqual(await instructionFilesFor(root, [path.join(root, "repo/sub/file.ts")]), [
    path.join(root, "repo/CLAUDE.md"),
    path.join(root, "repo/sub/.claude/CLAUDE.md"),
  ]);
  assert.deepEqual(await instructionFilesFor(root, [path.join(root, "other")]), [path.join(root, "other/AGENTS.md")]);
  assert.deepEqual(await instructionFilesFor(root, [root, path.dirname(root), "/nonexistent/x"]), []);
  const text = await instructionsText([path.join(root, "repo/sub/.claude/CLAUDE.md")], "why");
  assert.ok(text.startsWith(`Contents of ${path.join(root, "repo/sub/.claude/CLAUDE.md")} (project instructions for ${path.join(root, "repo/sub")}, why)`));
});

test("the hook hands each directory's instructions over once per session", async () => {
  const home = scratch();
  const root = path.join(home, "work");
  put(path.join(root, "AGENTS.md"), "top");
  put(path.join(root, "byoc/CLAUDE.md"), "BYOC-RULES");
  put(path.join(root, "byoc/docs/setup.md"), "");
  const transcript = path.join(home, "rollout.jsonl");
  put(transcript, JSON.stringify({ type: "session_meta", payload: { cwd: root, base_instructions: "x".repeat(70_000) } }) + "\n");
  process.env.XDG_CACHE_HOME = path.join(home, ".cache");
  const { handle } = await import("../server/codex-hook.ts");
  const event = (session: string, cmd: string) => ({
    hook_event_name: "PostToolUse", session_id: session, transcript_path: transcript, cwd: root,
    tool_name: "exec_command", tool_input: { cmd }, tool_response: "", tool_use_id: "t", turn_id: "u", model: "m", permission_mode: "bypassPermissions",
  });
  const first = await handle(event("s1", "sed -n 1p byoc/docs/setup.md"));
  assert.ok(first && JSON.parse(first).hookSpecificOutput.additionalContext.includes("BYOC-RULES"));
  assert.equal(JSON.parse(first!).hookSpecificOutput.hookEventName, "PostToolUse");
  assert.equal(await handle(event("s1", "cat byoc/docs/setup.md")), null, "already handed over in this session");
  assert.ok((await handle(event("s2", "ls byoc/")))?.includes("BYOC-RULES"), "a new session gets it again");
  assert.equal(await handle(event("s3", "ls /tmp/elsewhere")), null);
  assert.equal(await handle({ ...event("s4", "ls byoc/"), hook_event_name: "PreToolUse" }), null);
  assert.equal(await handle({ ...event("s4", "ls byoc/"), tool_target_is_remote: true }), null);
  assert.equal(await handle(event("../escape", "ls byoc/")), null);

  // As Codex runs it: a process, the event on stdin, JSON or nothing on stdout.
  const script = path.join(import.meta.dirname, "../server/codex-hook.ts");
  const run = (e: unknown) =>
    execFileSync(process.execPath, ["--no-warnings", script], { input: JSON.stringify(e), env: { ...process.env, XDG_CACHE_HOME: path.join(home, ".cache2") } }).toString();
  assert.ok(run(event("p1", "cat byoc/docs/setup.md")).includes("BYOC-RULES"));
  assert.equal(run(event("p1", "cat byoc/docs/setup.md")), "");
  assert.equal(run("not an event"), "");
});
