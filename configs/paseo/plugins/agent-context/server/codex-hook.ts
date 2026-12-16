// Codex PostToolUse hook (see instructions.ts): run as `node codex-hook.ts`,
// a hook event as JSON on stdin. Prints the instructions of the directories a
// tool call reached, each file once per session, or nothing. Never fails a
// turn: any error ends it quietly (and Codex's onFailure default continues).
//
// Per session, a directory holds the session's starting directory ("root")
// and one empty file per instruction file handed over, named by a hash of its
// path and created exclusively: tool calls run in parallel, and exactly one of
// them gets to hand a file over. A file is claimed only once it has been read.
import { createHash } from "node:crypto";
import { mkdir, open, readdir, readFile, rm, stat, writeFile } from "node:fs/promises";
import { homedir } from "node:os";
import path from "node:path";
import { formatInstruction, instructionFilesFor, pathsIn, readInstruction } from "./instructions.ts";

const STATE_DIR = path.join(process.env.XDG_CACHE_HOME || path.join(homedir(), ".cache"), "agent-context", "codex-sessions");
const STATE_TTL_MS = 14 * 24 * 3600_000;
const WHY = "loaded because you are now working there; they apply to work in that directory";

async function stdin(): Promise<string> {
  const chunks: Buffer[] = [];
  for await (const chunk of process.stdin) chunks.push(chunk as Buffer);
  return Buffer.concat(chunks).toString("utf8");
}

// The directory the session started in: Codex already read the instructions
// from its project root down to there. The rollout's first line says.
async function sessionRoot(event: Record<string, unknown>): Promise<string> {
  if (typeof event.transcript_path === "string") {
    try {
      const handle = await open(event.transcript_path, "r");
      try {
        const { buffer, bytesRead } = await handle.read(Buffer.alloc(512 * 1024), 0, 512 * 1024, 0);
        const first = buffer.subarray(0, bytesRead).toString("utf8").split("\n", 1)[0];
        const cwd = JSON.parse(first)?.payload?.cwd;
        if (typeof cwd === "string" && path.isAbsolute(cwd)) return cwd;
      } finally {
        await handle.close();
      }
    } catch {}
  }
  for (const key of ["workspace_cwd", "cwd"]) {
    const value = event[key];
    if (typeof value === "string" && path.isAbsolute(value)) return value;
  }
  throw new Error("no session directory");
}

// The session's root, recorded by whichever call got there first.
async function rootFor(sessionDir: string, event: Record<string, unknown>): Promise<string> {
  const file = path.join(sessionDir, "root");
  try {
    const recorded = (await readFile(file, "utf8")).trim();
    if (path.isAbsolute(recorded)) return recorded;
  } catch {}
  const root = await sessionRoot(event);
  try {
    await writeFile(file, root, { flag: "wx" });
    return root;
  } catch {
    const recorded = (await readFile(file, "utf8")).trim();
    return path.isAbsolute(recorded) ? recorded : root;
  }
}

async function sweep(): Promise<void> {
  for (const name of await readdir(STATE_DIR)) {
    const dir = path.join(STATE_DIR, name);
    if (Date.now() - (await stat(dir)).mtimeMs > STATE_TTL_MS) await rm(dir, { recursive: true, force: true }).catch(() => {});
  }
}

export async function handle(event: Record<string, unknown>): Promise<string | null> {
  if (event.hook_event_name !== "PostToolUse" || event.tool_target_is_remote === true) return null;
  const sessionId = String(event.session_id ?? "");
  if (!/^[\w-]+$/.test(sessionId)) return null;
  const sessionDir = path.join(STATE_DIR, sessionId);
  await mkdir(sessionDir, { recursive: true });
  const root = await rootFor(sessionDir, event);

  const input = event.tool_input as Record<string, unknown> | undefined;
  const base = typeof event.cwd === "string" && path.isAbsolute(event.cwd) ? event.cwd : root;
  const workdir = typeof input?.workdir === "string" ? path.resolve(base, input.workdir) : base;
  const blocks: string[] = [];
  for (const file of await instructionFilesFor(root, [...pathsIn(input, workdir), workdir])) {
    const claim = path.join(sessionDir, createHash("sha1").update(file).digest("hex"));
    try {
      await stat(claim);
      continue; // handed over already
    } catch {}
    let text: string;
    try {
      text = await readInstruction(file);
    } catch {
      continue; // unreadable now: left unclaimed, for a later call
    }
    try {
      await writeFile(claim, "", { flag: "wx" });
    } catch {
      continue; // a parallel call claimed it first
    }
    blocks.push(formatInstruction(file, text, WHY));
  }
  if (Math.random() < 0.02) await sweep().catch(() => {});
  if (blocks.length === 0) return null;
  return JSON.stringify({ hookSpecificOutput: { hookEventName: "PostToolUse", additionalContext: blocks.join("\n\n") } });
}

if (process.argv[1] && path.resolve(process.argv[1]) === path.resolve(new URL(import.meta.url).pathname)) {
  try {
    const out = await handle(JSON.parse(await stdin()));
    if (out) process.stdout.write(out + "\n");
  } catch {}
}
