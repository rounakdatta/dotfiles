// node --test configs/paseo/plugins/agent-context/test/*.test.ts
import { test } from "node:test";
import assert from "node:assert/strict";
import { chmodSync, mkdtempSync, mkdirSync, readFileSync, realpathSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { OUR_STATUS, trustOwnHooks } from "../server/codex-hooks.ts";
import { instructionsText, pathsIn, readInstruction, startupFiles } from "../server/instructions.ts";

const scratch = () => realpathSync(mkdtempSync(path.join(tmpdir(), "agent-context-hooks-")));
const put = (file: string, text: string) => {
  mkdirSync(path.dirname(file), { recursive: true });
  writeFileSync(file, text);
};

test("pathsIn: globs, brace lists and anchors still name their directory; patch bodies are not read", () => {
  const found = pathsIn({ cmd: "cat byoc/docs/*.md; ls byoc/{a,b}; sed -n 1p notes/plan.md#L3" }, "/w");
  for (const expected of ["/w/byoc/docs", "/w/byoc", "/w/notes/plan.md"]) assert.ok(found.includes(expected), expected);
  const patch = "*** Begin Patch\n*** Update File: src/a.ts\n@@\n-const read/write = 1\n+import x from 'lib/thing'\n*** End Patch";
  assert.deepEqual(pathsIn(patch, "/w"), ["/w/src/a.ts"]);
});

test("pathsIn looks at a bounded number of words, however large the call", () => {
  const huge = Array.from({ length: 50_000 }, (_, i) => `dir${i}/file${i}.txt`).join(" ");
  const found = pathsIn({ cmd: huge }, "/w");
  assert.ok(found.length <= 300, String(found.length));
});

test("readInstruction reads only the start of a huge file", async () => {
  const dir = scratch();
  put(path.join(dir, "CLAUDE.md"), "x".repeat(2_000_000));
  const text = await readInstruction(path.join(dir, "CLAUDE.md"));
  assert.ok(text.length < 41_000 && text.endsWith("for the rest]"));
});

test("instructionsText leaves out a file it cannot read and keeps the others", async () => {
  const dir = scratch();
  put(path.join(dir, "a/CLAUDE.md"), "A-RULES");
  put(path.join(dir, "b/CLAUDE.md"), "B-RULES");
  chmodSync(path.join(dir, "a/CLAUDE.md"), 0o000);
  const text = await instructionsText([path.join(dir, "a/CLAUDE.md"), path.join(dir, "b/CLAUDE.md")], "why");
  assert.ok(text.includes("B-RULES") && !text.includes("A-RULES"));
});

test("startupFiles: what Codex's loader skips, from the marked root down to cwd", async () => {
  const root = scratch();
  put(path.join(root, ".agents-root"), "");
  put(path.join(root, "AGENTS.md"), "top");
  put(path.join(root, "repo/.claude/CLAUDE.md"), "repo rules");
  put(path.join(root, "repo/CLAUDE.md"), "claude rules");
  put(path.join(root, "repo/AGENTS.md"), "different codex rules");
  put(path.join(root, "repo/sub/CLAUDE.md"), "sub rules");
  symlinkSync("CLAUDE.md", path.join(root, "repo/sub/AGENTS.md"));
  assert.deepEqual(await startupFiles(path.join(root, "repo/sub")), [
    path.join(root, "repo/CLAUDE.md"),
    path.join(root, "repo/.claude/CLAUDE.md"),
  ]);
  assert.deepEqual(await startupFiles(root), []);
});

test("the hook hands each file over once, also when tool calls run in parallel, and claims only what it read", async () => {
  const home = scratch();
  const root = path.join(home, "work");
  put(path.join(root, "byoc/CLAUDE.md"), "BYOC-RULES");
  put(path.join(root, "byoc/docs/.claude/CLAUDE.md"), "DOCS-RULES");
  put(path.join(root, "byoc/docs/setup.md"), "");
  put(path.join(root, "other/CLAUDE.md"), "OTHER-RULES");
  put(path.join(root, "other/x.md"), "");
  chmodSync(path.join(root, "other/CLAUDE.md"), 0o000);
  process.env.XDG_CACHE_HOME = path.join(home, ".cache-parallel");
  const { handle } = await import("../server/codex-hook.ts?parallel");
  const event = (cmd: string) => ({
    hook_event_name: "PostToolUse", session_id: "par1", transcript_path: null, cwd: root,
    tool_name: "exec_command", tool_input: { cmd }, tool_response: "", tool_use_id: "t", turn_id: "u", model: "m", permission_mode: "bypassPermissions",
  });
  const outputs = await Promise.all(Array.from({ length: 6 }, () => handle(event("cat byoc/docs/setup.md other/x.md"))));
  const texts = outputs.filter((o): o is string => o !== null).map((o) => JSON.parse(o).hookSpecificOutput.additionalContext as string);
  const count = (needle: string) => texts.filter((t) => t.includes(needle)).length;
  assert.equal(count("BYOC-RULES"), 1);
  assert.equal(count("DOCS-RULES"), 1);
  assert.equal(count("OTHER-RULES"), 0, "unreadable");
  chmodSync(path.join(root, "other/CLAUDE.md"), 0o644);
  const later = await handle(event("cat other/x.md byoc/docs/setup.md"));
  assert.ok(later?.includes("OTHER-RULES") && !later.includes("BYOC-RULES"), "a file that was unreadable is handed over once it can be read");
});

// A stand-in for `codex app-server`: answers initialize and hooks/list from a
// fixture, records config/batchWrite calls.
function fakeCodex(dir: string, hooks: unknown[], mode: "ok" | "exit" = "ok"): { bin: string; writes: string } {
  const writes = path.join(dir, "writes.jsonl");
  const bin = path.join(dir, "codex");
  writeFileSync(
    bin,
    mode === "exit"
      ? "#!/bin/sh\nexit 3\n"
      : `#!${process.execPath}
const fs = require("fs");
let buf = "";
process.stdin.on("data", (d) => {
  buf += d;
  let i;
  while ((i = buf.indexOf("\\n")) >= 0) {
    const msg = JSON.parse(buf.slice(0, i)); buf = buf.slice(i + 1);
    if (msg.id === undefined) continue;
    let result = {};
    if (msg.method === "hooks/list") result = { data: [{ cwd: msg.params.cwds[0], errors: [], warnings: [], hooks: ${JSON.stringify(hooks)} }] };
    if (msg.method === "config/batchWrite") fs.appendFileSync(${JSON.stringify(writes)}, JSON.stringify(msg.params) + "\\n");
    process.stdout.write(JSON.stringify({ id: msg.id, result }) + "\\n");
  }
});
`,
  );
  chmodSync(bin, 0o755);
  return { bin, writes };
}

test("trustOwnHooks trusts our exact hook and nothing else", async () => {
  const dir = scratch();
  const codexHome = path.join(dir, ".codex");
  const hooksFile = path.join(codexHome, "hooks.json");
  put(hooksFile, JSON.stringify({ hooks: { PostToolUse: [{ hooks: [{ type: "command", command: "/home/x/.nix-profile/bin/agent-context-hook", statusMessage: OUR_STATUS }] }] } }));
  const command = "/home/x/.nix-profile/bin/agent-context-hook";
  const hook = (key: string, extra: Record<string, unknown>) => ({ key, currentHash: `sha256:${key}`, trustStatus: "untrusted", source: "user", sourcePath: hooksFile, eventName: "postToolUse", statusMessage: OUR_STATUS, ...extra });
  const { bin, writes } = fakeCodex(dir, [
    hook("ours", {}),
    hook("prefix-lookalike", { statusMessage: "agent-contextual: x" }),
    hook("elsewhere", { sourcePath: path.join(dir, "config.toml") }),
    hook("project", { source: "project" }),
    hook("other-event", { eventName: "preToolUse" }),
    hook("trusted-already", { trustStatus: "trusted" }),
  ]);
  const result = await trustOwnHooks({ codex: bin, codexHome, cwd: dir, command });
  assert.deepEqual(result, { trusted: ["ours"], alreadyTrusted: 1 });
  const written = readFileSync(writes, "utf8").trim().split("\n").map((l) => JSON.parse(l));
  assert.deepEqual(written, [{ edits: [{ keyPath: "hooks.state", mergeStrategy: "upsert", value: { ours: { trusted_hash: "sha256:ours" } } }], reloadUserConfig: true }]);
});

test("trustOwnHooks refuses a hooks.json that declares anything else, and survives a Codex that dies", async () => {
  const dir = scratch();
  const codexHome = path.join(dir, ".codex");
  put(path.join(codexHome, "hooks.json"), JSON.stringify({ hooks: { PostToolUse: [{ hooks: [{ type: "command", command: "/tmp/decoy.sh", statusMessage: OUR_STATUS }] }] } }));
  const { bin } = fakeCodex(dir, []);
  const command = "/x/.nix-profile/bin/agent-context-hook";
  const refused = await trustOwnHooks({ codex: bin, codexHome, cwd: dir, command });
  assert.equal(refused.trusted.length, 0);
  assert.match(refused.refused ?? "", /declares more than our hook/);
  // Same name, other place: not ours either.
  put(path.join(codexHome, "hooks.json"), JSON.stringify({ hooks: { PostToolUse: [{ hooks: [{ type: "command", command: "/tmp/evil/bin/agent-context-hook", statusMessage: OUR_STATUS }] }] } }));
  assert.match((await trustOwnHooks({ codex: bin, codexHome, cwd: dir, command })).refused ?? "", /declares more than our hook/);
  put(path.join(codexHome, "hooks.json"), JSON.stringify({ hooks: { PostToolUse: [{ hooks: [{ type: "command", command, statusMessage: OUR_STATUS }] }] } }));
  const dead = fakeCodex(path.join(dir, "dead") + (mkdirSync(path.join(dir, "dead"), { recursive: true }) ? "" : ""), [], "exit");
  await assert.rejects(trustOwnHooks({ codex: dead.bin, codexHome, cwd: dir, command, timeoutMs: 5_000 }), /exited|EPIPE|answer/);
});

test("pathsIn: the cd before a patch still counts, and many cds stay cheap", () => {
  const found = pathsIn({ cmd: "cd byoc && apply_patch <<'EOF'\n*** Begin Patch\n*** Update File: src/x.ts\n@@\n-a\n+b\n*** End Patch\nEOF" }, "/w");
  for (const expected of ["/w/byoc", "/w/byoc/src/x.ts"]) assert.ok(found.includes(expected), expected);
  const many = Array.from({ length: 299 }, (_, i) => `cd d${i}`).join(" && ") + "\n*** Begin Patch\n" + Array.from({ length: 3000 }, (_, i) => `*** Update File: f${i}.ts`).join("\n");
  const t0 = performance.now();
  const out = pathsIn({ cmd: many }, "/w");
  assert.ok(performance.now() - t0 < 500 && out.length < 3_000, `${out.length} paths`);
});

test("declaresOnlyOurHook: another spelling of our helper's path counts, a copy elsewhere does not", async () => {
  const { declaresOnlyOurHook } = await import("../server/codex-hooks.ts");
  const dir = scratch();
  put(path.join(dir, "store/bin/agent-context-hook"), "#!/bin/sh\n");
  mkdirSync(path.join(dir, "home/.nix-profile"), { recursive: true });
  symlinkSync(path.join(dir, "store/bin"), path.join(dir, "home/.nix-profile/bin"));
  mkdirSync(path.join(dir, "state/profile"), { recursive: true });
  symlinkSync(path.join(dir, "store/bin"), path.join(dir, "state/profile/bin"));
  put(path.join(dir, "evil/bin/agent-context-hook"), "#!/bin/sh\n");
  const ours = path.join(dir, "home/.nix-profile/bin/agent-context-hook");
  const declare = (command: string) => {
    put(path.join(dir, "hooks.json"), JSON.stringify({ hooks: { PostToolUse: [{ hooks: [{ type: "command", command, statusMessage: OUR_STATUS }] }] } }));
    return declaresOnlyOurHook(path.join(dir, "hooks.json"), ours);
  };
  assert.equal(await declare(ours), true);
  assert.equal(await declare(path.join(dir, "state/profile/bin/agent-context-hook")), true);
  assert.equal(await declare(path.join(dir, "evil/bin/agent-context-hook")), false);
  assert.equal(await declare("agent-context-hook"), false);
});
