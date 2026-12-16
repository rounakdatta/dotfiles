// A stand-in for `codex app-server`: answers each method from `answers` (a
// result, or {error}), and records what it was asked in asked.jsonl.
import { chmodSync, writeFileSync } from "node:fs";
import path from "node:path";

export function fakeCodex(dir: string, answers: Record<string, unknown>, mode: "ok" | "exit" = "ok"): { bin: string; asked: string } {
  const asked = path.join(dir, "asked.jsonl");
  const bin = path.join(dir, "codex");
  writeFileSync(
    bin,
    mode === "exit"
      ? "#!/bin/sh\nexit 3\n"
      : `#!${process.execPath}
const fs = require("fs");
const answers = ${JSON.stringify(answers)};
let buf = "";
process.stdin.on("data", (d) => {
  buf += d;
  let i;
  while ((i = buf.indexOf("\\n")) >= 0) {
    const msg = JSON.parse(buf.slice(0, i)); buf = buf.slice(i + 1);
    if (msg.id === undefined) continue;
    fs.appendFileSync(${JSON.stringify(asked)}, JSON.stringify({ method: msg.method, params: msg.params }) + "\\n");
    const a = answers[msg.method] ?? {};
    process.stdout.write(JSON.stringify(a.error ? { id: msg.id, error: a.error } : { id: msg.id, result: a }) + "\\n");
  }
});
`,
  );
  chmodSync(bin, 0o755);
  return { bin, asked };
}
