// node --test configs/paseo/plugins/agent-context/test/*.test.ts  (Node 22.18+ strips the types)
import { test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, mkdirSync, writeFileSync, realpathSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { INDEX_CAP_CHARS, memoryDir, memoryInstructions, memoryRoot, memorySection, projectSlug } from "../server/memory.ts";
import { earlierSessions, locate, parseClaude, parseCodex, view } from "../server/transcripts.ts";

const scratch = () => realpathSync(mkdtempSync(path.join(tmpdir(), "agent-context-")));
const git = (cwd: string, ...args: string[]) =>
  execFileSync("git", ["-c", "user.email=t@example.com", "-c", "user.name=t", "-c", "commit.gpgsign=false", ...args], { cwd, stdio: "pipe" });
const jsonl = (...rows: unknown[]) => rows.map((r) => JSON.stringify(r)).join("\n") + "\n";

test("projectSlug is Claude Code's folder name", () => {
  assert.equal(projectSlug("/home/rounak/personal"), "-home-rounak-personal");
  assert.equal(projectSlug("/home/rounak/.paseo/plugin-data/hopkins/thread"), "-home-rounak--paseo-plugin-data-hopkins-thread");
  // Long names: the value Claude Code 2.1.318 itself reported for this 265-character path.
  const long = "/tmp/cx-research/memtest/" + "long-directory-name-".repeat(12);
  assert.equal(
    projectSlug(long),
    "-tmp-cx-research-memtest-" + "long-directory-name-".repeat(8) + "long-directory--ze3wl3",
  );
});

test("memoryRoot: a repository's main checkout, else the directory itself", async () => {
  const dir = scratch();
  mkdirSync(path.join(dir, "plain/sub"), { recursive: true });
  mkdirSync(path.join(dir, "repo/sub"), { recursive: true });
  git(path.join(dir, "repo"), "init", "-q");
  git(path.join(dir, "repo"), "commit", "-q", "--allow-empty", "-m", "init");
  git(path.join(dir, "repo"), "worktree", "add", "-q", path.join(dir, "wt"), "-b", "wt");
  assert.equal(await memoryRoot(path.join(dir, "plain")), path.join(dir, "plain"));
  assert.equal(await memoryRoot(path.join(dir, "plain/sub")), path.join(dir, "plain/sub"));
  assert.equal(await memoryRoot(path.join(dir, "repo")), path.join(dir, "repo"));
  assert.equal(await memoryRoot(path.join(dir, "repo/sub")), path.join(dir, "repo"));
  assert.equal(await memoryRoot(path.join(dir, "wt")), path.join(dir, "repo"));
  assert.equal(await memoryRoot(path.join(dir, "missing")), path.join(dir, "missing"));
});

test("memorySection reads the index of the project's folder, making the folder", async () => {
  const dir = scratch();
  const claude = path.join(dir, "claude");
  const cwd = path.join(dir, "work");
  mkdirSync(cwd);
  const empty = await memorySection(cwd, claude);
  assert.match(empty, /MEMORY\.md\) is empty so far/);
  writeFileSync(path.join(memoryDir(claude, cwd), "MEMORY.md"), "- [Likes tea](likes-tea.md) — green, no sugar\n");
  const full = await memorySection(cwd, claude);
  assert.ok(full.includes(`${memoryDir(claude, cwd)}/`));
  assert.ok(full.includes("- [Likes tea](likes-tea.md) — green, no sugar"));
});

test("memoryInstructions caps a runaway index at a line and says where the rest is", () => {
  const line = "- [x](x.md) — " + "y".repeat(80) + "\n";
  const index = line.repeat(Math.ceil((INDEX_CAP_CHARS * 1.5) / line.length));
  const text = memoryInstructions("/m", index);
  assert.ok(text.length < INDEX_CAP_CHARS + 6_000);
  assert.ok(text.includes("[The index continues in /m/MEMORY.md; read the rest there.]"));
  assert.ok(!text.includes("y".repeat(80) + "[The"), "cut at a line end");
  const noNewline = memoryInstructions("/m", "z".repeat(INDEX_CAP_CHARS + 10));
  assert.ok(noNewline.includes("z".repeat(INDEX_CAP_CHARS)));
});

function paseoHomeWith(record: unknown): string {
  const home = scratch();
  mkdirSync(path.join(home, "agents/home-x-personal"), { recursive: true });
  writeFileSync(path.join(home, "agents/home-x-personal/agent-1.json"), JSON.stringify(record));
  return home;
}

test("earlierSessions: during a switch, the session being left; on a resume, only the previous ones", async () => {
  const claude1 = { provider: "claude", sessionId: "c1", nativeHandle: "c1" };
  const codex1 = { provider: "codex", sessionId: "x1" };
  // Switching claude -> codex: the record still holds claude's session.
  let home = paseoHomeWith({ id: "agent-1", provider: "claude", persistence: claude1 });
  assert.deepEqual(await earlierSessions(home, "agent-1", "codex"), [{ provider: "claude", sessionId: "c1" }]);
  // Resuming the codex session afterwards.
  home = paseoHomeWith({ id: "agent-1", provider: "codex", persistence: codex1, previousSessions: [claude1] });
  assert.deepEqual(await earlierSessions(home, "agent-1", "codex"), [{ provider: "claude", sessionId: "c1" }]);
  // Switching back to claude: both earlier sessions, oldest first, no duplicates.
  home = paseoHomeWith({ id: "agent-1", provider: "codex", persistence: codex1, previousSessions: [claude1, claude1] });
  assert.deepEqual(await earlierSessions(home, "agent-1", "claude"), [
    { provider: "claude", sessionId: "c1" },
    { provider: "codex", sessionId: "x1" },
  ]);
  // A chat that never switched, an unknown agent, a hostile id.
  home = paseoHomeWith({ id: "agent-1", provider: "codex", persistence: codex1 });
  assert.deepEqual(await earlierSessions(home, "agent-1", "codex"), []);
  assert.deepEqual(await earlierSessions(home, "nobody", "codex"), []);
  assert.deepEqual(await earlierSessions(home, "../agents/home-x-personal/agent-1", "claude"), []);
});

test("locate finds each provider's transcript, or says it is missing", async () => {
  const dir = scratch();
  const claudeDir = path.join(dir, ".claude");
  const codexHome = path.join(dir, ".codex");
  mkdirSync(path.join(claudeDir, "projects/-home-x-personal"), { recursive: true });
  writeFileSync(path.join(claudeDir, "projects/-home-x-personal/c1.jsonl"), "{}\n");
  mkdirSync(path.join(codexHome, "sessions/2026/12/15"), { recursive: true });
  mkdirSync(path.join(codexHome, "sessions/2026/12/16"), { recursive: true });
  writeFileSync(path.join(codexHome, "sessions/2026/12/16/rollout-2026-12-16T10-00-00-x1.jsonl"), "{}\n{}\n");
  const dirs = { claudeDir, codexHome };
  assert.equal((await locate({ provider: "claude", sessionId: "c1" }, dirs)).file, path.join(claudeDir, "projects/-home-x-personal/c1.jsonl"));
  const codex = await locate({ provider: "codex", sessionId: "x1" }, dirs);
  assert.equal(codex.file, path.join(codexHome, "sessions/2026/12/16/rollout-2026-12-16T10-00-00-x1.jsonl"));
  assert.equal(codex.bytes, 6);
  assert.equal((await locate({ provider: "claude", sessionId: "gone" }, dirs)).file, null);
  assert.equal((await locate({ provider: "opencode", sessionId: "o1" }, dirs)).file, null);
});

test("parseClaude keeps the conversation, its tools and its compactions, and nothing else", () => {
  const raw = jsonl(
    { type: "user", timestamp: "2026-12-16T10:00:00.000Z", message: { role: "user", content: "Fix the build" } },
    { type: "assistant", message: { content: [{ type: "thinking", thinking: "private" }, { type: "text", text: "Looking." }, { type: "tool_use", id: "t1", name: "Bash", input: { command: "make" } }] } },
    { type: "user", message: { content: [{ type: "tool_result", tool_use_id: "t1", content: [{ type: "text", text: "error: x.c:3" }], is_error: true }] } },
    { type: "user", isSidechain: true, message: { content: "sub-agent chatter" } },
    { type: "user", isMeta: true, message: { content: "<command-name>/clear</command-name>" } },
    { type: "api-request", data: "blob" },
    "not json",
    { type: "system", subtype: "compact_boundary", content: "Conversation compacted" },
    { type: "user", isCompactSummary: true, message: { content: "This session is being continued… Summary: the build broke on x.c" } },
    { type: "assistant", message: { content: [{ type: "text", text: "Fixed x.c." }] } },
  );
  const entries = parseClaude(raw);
  assert.deepEqual(
    entries.map((e) => [e.kind, e.text]),
    [
      ["user", "Fix the build"],
      ["assistant", "Looking."],
      ["tool", 'Bash {"command":"make"}'],
      ["result", "Bash error: error: x.c:3"],
      ["marker", "[Claude Code compacted the conversation here]"],
      ["summary", "This session is being continued… Summary: the build broke on x.c"],
      ["assistant", "Fixed x.c."],
    ],
  );
  assert.equal(entries[0].at, "2026-12-16T10:00:00.000Z");
  assert.deepEqual(entries.map((e) => e.n), [1, 2, 3, 4, 5, 6, 7]);
});

test("parseCodex skips what Codex injects and keeps the rest", () => {
  const item = (payload: unknown, type = "response_item") => ({ timestamp: "2026-12-16T11:00:00Z", type, payload });
  const raw = jsonl(
    item({ id: "s" }, "session_meta"),
    item({ type: "message", role: "developer", content: [{ type: "input_text", text: "<permissions instructions>…" }] }),
    item({ type: "message", role: "user", content: [{ type: "input_text", text: "# AGENTS.md instructions for /home/x\n\n<INSTRUCTIONS>…" }] }),
    item({ type: "message", role: "user", content: [{ type: "input_text", text: "<environment_context>…</environment_context>" }] }),
    item({ type: "message", role: "user", content: [{ type: "input_text", text: "Deploy it" }] }),
    item({ type: "reasoning", summary: [] }),
    item({ type: "function_call", name: "exec_command", call_id: "c1", arguments: '{"cmd":"kubectl get pods"}' }),
    item({ type: "function_call_output", call_id: "c1", output: "pod/a Running" }),
    item({ type: "custom_tool_call", name: "apply_patch", call_id: "c2", input: "*** Begin Patch" }),
    item({ type: "custom_tool_call_output", call_id: "c2", output: { content: [{ type: "input_text", text: "Done" }] } }),
    item({ type: "event_msg", payload: { type: "agent_message" } }, "event_msg"),
    item({ message: "Summary of the deploy so far" }, "compacted"),
    item({ type: "message", role: "assistant", content: [{ type: "output_text", text: "Deployed." }] }),
  );
  assert.deepEqual(
    parseCodex(raw).map((e) => [e.kind, e.text]),
    [
      ["user", "Deploy it"],
      ["tool", 'exec_command {"cmd":"kubectl get pods"}'],
      ["result", "exec_command result: pod/a Running"],
      ["tool", "apply_patch *** Begin Patch"],
      ["result", "apply_patch result: Done"],
      ["marker", "[Codex compacted the conversation here]"],
      ["summary", "Summary of the deploy so far"],
      ["assistant", "Deployed."],
    ],
  );
});

test("view: the latest part by default, pages, searches, and one entry in full", () => {
  const entries = Array.from({ length: 100 }, (_, i) => ({
    n: i + 1,
    at: null,
    kind: (i % 2 ? "assistant" : "user") as "user" | "assistant",
    text: i === 41 ? "needle " + "x".repeat(9000) : `message ${i + 1}`,
  }));
  const tail = view(entries, {});
  assert.match(tail, /^entries #61–#100 of 100/);
  assert.ok(tail.includes("#100 [assistant]\nmessage 100"));
  assert.ok(!tail.includes("#60 "));
  assert.match(view(entries, { from: 1, limit: 3 }), /^entries #1–#3 of 100/);
  const found = view(entries, { query: "NEEDLE" });
  assert.match(found, /^1 entries mention "NEEDLE" .*; 100 entries in all/);
  assert.ok(found.includes("ask for this entry in full"), "long entries are clipped");
  assert.ok(view(entries, { entry: 42 }).includes("x".repeat(9000)), "but not when asked for in full");
  assert.match(view(entries, { entry: 500 }), /no entry #500/);
  assert.match(view(entries, { query: "absent" }), /no entry mentions/);
  assert.match(view([], {}), /no conversation/);
});

test("view: a search hit on a tool call shows its output, and a hit on output shows its call", () => {
  const entries = parseClaude(
    jsonl(
      { type: "user", message: { content: "read the token" } },
      { type: "assistant", message: { content: [{ type: "tool_use", id: "t1", name: "Bash", input: { command: "cat token.txt" } }] } },
      { type: "user", message: { content: [{ type: "tool_result", tool_use_id: "t1", content: "mt38olO555" }] } },
      { type: "assistant", message: { content: [{ type: "text", text: "Done reading." }] } },
    ),
  );
  const byCall = view(entries, { query: "token.txt" });
  assert.ok(byCall.includes("#2 [tool]") && byCall.includes("#3 [result]\nBash result: mt38olO555"));
  assert.ok(!byCall.includes("#4 "));
  const byOutput = view(entries, { query: "mt38olO555" });
  assert.ok(byOutput.includes('#2 [tool]\nBash {"command":"cat token.txt"}') && byOutput.includes("#3 [result]"));
});
