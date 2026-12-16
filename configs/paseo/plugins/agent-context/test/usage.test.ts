// node --test configs/paseo/plugins/agent-context/test/*.test.ts
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, readdirSync, realpathSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { refreshUsage, reportUsage, windowsOf, type CodexUsage } from "../server/codex-usage.ts";
import { fakeCodex } from "./fake-codex.ts";

const scratch = () => realpathSync(mkdtempSync(path.join(tmpdir(), "agent-context-usage-")));
const NOW = Date.UTC(2026, 11, 16, 16, 0, 0);
const CHATGPT = { account: { type: "chatgpt", email: "test@example.com", planType: "team" } };
const LIMITS = {
  rateLimits: {
    planType: "team",
    primary: { usedPercent: 19, windowDurationMins: 300, resetsAt: NOW / 1000 + 3600 },
    secondary: { usedPercent: 3, windowDurationMins: 10080, resetsAt: NOW / 1000 + 6 * 86400 },
  },
};
const written = (file: string): CodexUsage => JSON.parse(readFileSync(file, "utf8"));

test("windowsOf sorts the windows by length, whatever slot they come in", () => {
  assert.deepEqual(windowsOf(LIMITS.rateLimits, NOW), {
    fiveHour: { percent: 19, resetsAt: "2026-12-16T17:00:00.000Z" },
    week: { percent: 3, resetsAt: "2026-12-22T16:00:00.000Z" },
  });
  // A plan with only a weekly window reports it first.
  assert.deepEqual(windowsOf({ primary: { usedPercent: 40, windowDurationMins: 10080, resetsAt: NOW / 1000 + 60 }, secondary: null }, NOW), {
    week: { percent: 40, resetsAt: "2026-12-16T16:01:00.000Z" },
  });
  // Unused yet: the window starts with the next turn.
  assert.deepEqual(windowsOf({ primary: { usedPercent: 0, windowDurationMins: 300, resetsAt: null } }, NOW).fiveHour?.resetsAt, "2026-12-16T21:00:00.000Z");
  for (const odd of [null, undefined, {}, { primary: { usedPercent: "19", windowDurationMins: 300 } }, { primary: { usedPercent: 5, windowDurationMins: null } }]) {
    assert.deepEqual(windowsOf(odd, NOW), {});
  }
});

test("refreshUsage writes the numbers, no identity, readable by its owner only", async () => {
  const dir = scratch();
  const file = path.join(dir, "cache/codex-usage/usage.json");
  const { bin } = fakeCodex(dir, { "account/read": CHATGPT, "account/rateLimits/read": LIMITS });
  await refreshUsage({ codex: bin, file, now: () => NOW });
  assert.deepEqual(written(file), {
    signedIn: true,
    checkedAt: "2026-12-16T16:00:00.000Z",
    plan: "team",
    fiveHour: { percent: 19, resetsAt: "2026-12-16T17:00:00.000Z" },
    week: { percent: 3, resetsAt: "2026-12-22T16:00:00.000Z" },
    fetchedAt: "2026-12-16T16:00:00.000Z",
  });
  assert.ok(!readFileSync(file, "utf8").includes("example.com"));
  assert.equal(statSync(file).mode & 0o777, 0o600);
  assert.deepEqual(readdirSync(path.dirname(file)), ["usage.json"], "no temporary file left");
});

test("a dead login is written as signed out, with the last reading's own time kept", async () => {
  const dir = scratch();
  const file = path.join(dir, "usage.json");
  const good = fakeCodex(dir, { "account/read": CHATGPT, "account/rateLimits/read": LIMITS });
  await refreshUsage({ codex: good.bin, file, now: () => NOW });
  const later = NOW + 3600_000;
  // Codex's own words for each: no login, a login it cannot renew, one OpenAI refuses.
  const dead = [
    { "account/read": { account: null, requiresOpenaiAuth: true } },
    { "account/read": { error: { code: -32603, message: "Your access token could not be refreshed. Please log out and sign in again." } } },
    { "account/read": CHATGPT, "account/rateLimits/read": { error: { code: -32603, message: "failed to fetch codex rate limits: GET https://chatgpt.com/backend-api/wham/usage failed: 401 Unauthorized" } } },
  ];
  for (const answers of dead) {
    const { bin } = fakeCodex(dir, answers);
    await refreshUsage({ codex: bin, file, now: () => later });
    const now = written(file);
    assert.deepEqual([now.signedIn, now.checkedAt, now.fetchedAt, now.week?.percent], [false, "2026-12-16T17:00:00.000Z", "2026-12-16T16:00:00.000Z", 3]);
  }
});

test("when Codex cannot be asked, the file stays as it was and ages", async () => {
  const dir = scratch();
  const file = path.join(dir, "usage.json");
  const good = fakeCodex(dir, { "account/read": CHATGPT, "account/rateLimits/read": LIMITS });
  await refreshUsage({ codex: good.bin, file, now: () => NOW });
  const before = readFileSync(file, "utf8");
  for (const [answers, mode] of [
    [{ "account/read": CHATGPT, "account/rateLimits/read": { error: { code: -32603, message: "failed to fetch codex rate limits: error sending request" } } }, "ok"],
    [{}, "exit"],
  ] as const) {
    const { bin } = fakeCodex(dir, answers, mode);
    await assert.rejects(refreshUsage({ codex: bin, file, now: () => NOW + 60_000, timeoutMs: 5_000 }));
    assert.equal(readFileSync(file, "utf8"), before);
  }
});

test("an API-key login is signed in, with no windows to show", async () => {
  const dir = scratch();
  const file = path.join(dir, "usage.json");
  const { bin } = fakeCodex(dir, { "account/read": { account: { type: "apiKey" } } });
  assert.deepEqual(await refreshUsage({ codex: bin, file, now: () => NOW }), { signedIn: true, checkedAt: "2026-12-16T16:00:00.000Z", plan: null });
});

test("reportUsage keeps reading until stopped, and speaks only when what it sees changes", async () => {
  const dir = scratch();
  const file = path.join(dir, "usage.json");
  const { bin, asked } = fakeCodex(dir, { "account/read": CHATGPT, "account/rateLimits/read": LIMITS });
  const lines: string[] = [];
  const stop = reportUsage({ codex: bin, file, firstMs: 1, everyMs: 5, log: (line) => lines.push(line) });
  const reads = () => { try { return readFileSync(asked, "utf8").split("account/rateLimits/read").length - 1; } catch { return 0; } };
  for (let i = 0; i < 400 && reads() < 3; i++) await new Promise((r) => setTimeout(r, 25));
  stop();
  assert.ok(reads() >= 3, `${reads()} reads`);
  assert.deepEqual(lines, ["[agent-context] Codex usage: read"]);
  await new Promise((r) => setTimeout(r, 400));
  const settled = reads();
  await new Promise((r) => setTimeout(r, 300));
  assert.equal(reads(), settled, "no reads after stop");
});
