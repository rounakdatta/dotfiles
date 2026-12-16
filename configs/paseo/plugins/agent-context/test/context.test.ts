// node --test configs/paseo/plugins/agent-context/test/*.test.ts  (Node 22.18+ strips the types)
import { test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, mkdirSync, writeFileSync, realpathSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { INDEX_CAP_CHARS, memoryDir, memoryInstructions, memoryRoot, memorySection, projectSlug } from "../server/memory.ts";
import { earlierSessions, listSessions, locate, parseClaude, parseCodex, parseFile, readEarlier, view, type Located } from "../server/transcripts.ts";

const scratch = () => realpathSync(mkdtempSync(path.join(tmpdir(), "agent-context-")));
const git = (cwd: string, ...args: string[]) =>
  execFileSync("git", ["-c", "user.email=t@example.com", "-c", "user.name=t", "-c", "commit.gpgsign=false", ...args], { cwd, stdio: "pipe" });
const jsonl = (...rows: unknown[]) => rows.map((r) => JSON.stringify(r)).join("\n") + "\n";

test("projectSlug is Claude Code's folder name", () => {
  assert.equal(projectSlug("/home/rounak/personal"), "-home-rounak-personal");
  assert.equal(projectSlug("/home/rounak/.paseo/plugin-data/hopkins/thread"), "-home-rounak--paseo-plugin-data-hopkins-thread");
  // 200 characters are kept as they are; one more gains a hash.
  assert.equal(projectSlug("/" + "a".repeat(199)), "-" + "a".repeat(199));
  assert.match(projectSlug("/" + "a".repeat(200)), /^-a{199}-[0-9a-z]+$/);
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
  const kept = text.slice(text.indexOf("## The memory index"), text.indexOf("[The index continues"));
  assert.ok(kept.trimEnd().endsWith("y".repeat(80)), "the last kept line is a whole index line");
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
  // An id that walks out of agents/<dir>/: a record waiting there is never read.
  writeFileSync(path.join(home, "agents/outside.json"), JSON.stringify({ id: "x", provider: "codex", persistence: claude1 }));
  assert.deepEqual(await earlierSessions(home, "../outside", "claude"), []);
  // A session id that is not an id is dropped.
  home = paseoHomeWith({ id: "agent-1", provider: "codex", persistence: { provider: "claude", sessionId: "../../etc/passwd" } });
  assert.deepEqual(await earlierSessions(home, "agent-1", "claude"), []);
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
  mkdirSync(path.join(codexHome, "archived_sessions"), { recursive: true });
  writeFileSync(path.join(codexHome, "archived_sessions/rollout-2026-11-01T10-00-00-x0.jsonl"), "{}\n");
  assert.equal((await locate({ provider: "codex", sessionId: "x0" }, dirs)).file, path.join(codexHome, "archived_sessions/rollout-2026-11-01T10-00-00-x0.jsonl"));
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
  assert.ok(found.includes("read this entry in full with entry: 42"), "long entries are clipped, with the way to read them whole");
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

test("parseClaude keeps messages typed while a turn ran, and survives odd content", () => {
  const entries = parseClaude(
    jsonl(
      { type: "user", message: { content: "start" } },
      { type: "attachment", attachment: { type: "queued_command", commandMode: "prompt", prompt: "also check the logs" } },
      { type: "attachment", attachment: { type: "queued_command", commandMode: "bash", prompt: "ls" } },
      { type: "assistant", message: { content: [null, 7, { type: "text", text: "ok" }] } },
      { type: "user", message: null },
    ),
  );
  assert.deepEqual(entries.map((e) => [e.kind, e.text]), [["user", "start"], ["user", "also check the logs"], ["assistant", "ok"]]);
});

test("view pairs parallel tool calls with their own output", () => {
  const entries = parseClaude(
    jsonl(
      { type: "assistant", message: { content: [
        { type: "tool_use", id: "A", name: "Bash", input: { command: "cat alpha.txt" } },
        { type: "tool_use", id: "B", name: "Bash", input: { command: "cat beta.txt" } },
      ] } },
      { type: "user", message: { content: [
        { type: "tool_result", tool_use_id: "A", content: "ALPHA-OUT" },
        { type: "tool_result", tool_use_id: "B", content: "BETA-OUT" },
      ] } },
    ),
  );
  const onB = view(entries, { query: "beta.txt" });
  assert.ok(onB.includes("BETA-OUT") && !onB.includes("ALPHA-OUT"), onB);
  const onOutput = view(entries, { query: "ALPHA-OUT" });
  assert.ok(onOutput.includes("cat alpha.txt") && !onOutput.includes("beta.txt"), onOutput);
});

test("view says plainly when asked past the end, and a full entry is not sent round in circles", () => {
  const entries = Array.from({ length: 5 }, (_, i) => ({ n: i + 1, at: null, kind: "result" as const, text: i === 2 ? "r".repeat(150_000) : `r${i + 1}` }));
  assert.match(view(entries, { from: 9 }), /no entries from #9; entries run from #1 to #5/);
  assert.match(view(entries, { from: 4, limit: 2 }), /^entries #4–#5 of 5/);
  assert.ok(view(entries, {}).includes("read this entry in full with entry: 3"));
  const full = view(entries, { entry: 3 });
  assert.ok(full.includes("more characters not shown") && !full.includes("read this entry in full"));
  assert.match(view(entries, { entry: 0 }), /no entry #0/);
});

function located(dir: string, provider: string, sessionId: string, lines: unknown[] | null): Located {
  if (!lines) return { provider, sessionId, file: null, bytes: 0, mtimeMs: 0 };
  const file = path.join(dir, `${sessionId}.jsonl`);
  writeFileSync(file, jsonl(...lines));
  return { provider, sessionId, file, bytes: 1, mtimeMs: 0 };
}

test("sessions are numbered from the most recent, the same in the instructions and in the tool", async () => {
  const dir = scratch();
  const sessions = [
    located(dir, "claude", "c1", [{ type: "user", message: { content: "FIRST-CLAUDE" } }]),
    located(dir, "codex", "x1", [{ type: "response_item", payload: { type: "message", role: "user", content: [{ type: "input_text", text: "THEN-CODEX" }] } }]),
    located(dir, "claude", "c2", null),
  ];
  const listed = listSessions(sessions);
  assert.match(listed, /^- session 1 \(the most recent\): Claude Code c2, transcript not found/m);
  assert.match(listed, /^- session 2: Codex x1/m);
  assert.match(listed, /^- session 3: Claude Code c1/m);
  // No argument: the most recent session that has a transcript.
  const latest = await readEarlier(sessions, {});
  assert.ok(latest.text.startsWith("Session 2: Codex x1") && latest.text.includes("THEN-CODEX"), latest.text);
  assert.ok((await readEarlier(sessions, { session: 3 })).text.includes("FIRST-CLAUDE"));
  assert.equal((await readEarlier(sessions, { session: 1 })).isError, true);
  assert.equal((await readEarlier(sessions, { session: 4 })).isError, true);
  assert.equal((await readEarlier([], {})).isError, true);
});

test("parseFile streams the transcript and re-reads it once it changes", async () => {
  const dir = scratch();
  const file = path.join(dir, "t.jsonl");
  writeFileSync(file, jsonl({ type: "user", message: { content: "one" } }));
  assert.deepEqual((await parseFile("claude", file)).map((e) => e.text), ["one"]);
  writeFileSync(file, jsonl({ type: "user", message: { content: "one" } }, { type: "user", message: { content: "two" } }));
  assert.deepEqual((await parseFile("claude", file)).map((e) => e.text), ["one", "two"]);
  const huge = path.join(dir, "huge.jsonl");
  writeFileSync(huge, jsonl({ type: "user", message: { content: "x".repeat(300_000) } }));
  const [entry] = await parseFile("claude", huge);
  assert.ok(entry.text.length < 130_000 && entry.text.endsWith("more characters not kept]"));
});
