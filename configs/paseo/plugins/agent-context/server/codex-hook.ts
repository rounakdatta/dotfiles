// Codex PostToolUse hook (see instructions.ts): run as `node codex-hook.ts`,
// a hook event as JSON on stdin. Prints the instructions of the directories a
// tool call reached, each file once per session, or nothing. Never fails a
// turn: any error ends it quietly (and Codex's onFailure default continues).
import { mkdir, open, readFile, readdir, rename, stat, unlink, writeFile } from "node:fs/promises";
import { homedir } from "node:os";
import path from "node:path";
import { instructionFilesFor, instructionsText, pathsIn } from "./instructions.ts";

const STATE_DIR = path.join(process.env.XDG_CACHE_HOME || path.join(homedir(), ".cache"), "agent-context", "codex-sessions");
const STATE_TTL_MS = 14 * 24 * 3600_000;

interface State {
  root: string;
  loaded: string[];
}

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

async function sweep(): Promise<void> {
  for (const name of await readdir(STATE_DIR)) {
    const file = path.join(STATE_DIR, name);
    if (Date.now() - (await stat(file)).mtimeMs > STATE_TTL_MS) await unlink(file).catch(() => {});
  }
}

export async function handle(event: Record<string, unknown>): Promise<string | null> {
  if (event.hook_event_name !== "PostToolUse" || event.tool_target_is_remote === true) return null;
  const sessionId = String(event.session_id ?? "");
  if (!/^[\w-]+$/.test(sessionId)) return null;
  const stateFile = path.join(STATE_DIR, `${sessionId}.json`);
  let state: State | null = null;
  try {
    state = JSON.parse(await readFile(stateFile, "utf8"));
  } catch {}
  if (!state || typeof state.root !== "string" || !Array.isArray(state.loaded)) state = { root: await sessionRoot(event), loaded: [] };

  const input = event.tool_input as Record<string, unknown> | undefined;
  const base = typeof event.cwd === "string" ? event.cwd : state.root;
  const workdir = typeof input?.workdir === "string" ? path.resolve(base, input.workdir) : base;
  const files = (await instructionFilesFor(state.root, [...pathsIn(input, workdir), workdir])).filter((f) => !state!.loaded.includes(f));
  if (files.length === 0) return null;

  state.loaded.push(...files);
  await mkdir(STATE_DIR, { recursive: true });
  const temp = `${stateFile}.${process.pid}.tmp`;
  await writeFile(temp, JSON.stringify(state));
  await rename(temp, stateFile);
  if (Math.random() < 0.02) await sweep().catch(() => {});
  const text = await instructionsText(files, "loaded because you are now working there; they apply to work in that directory");
  return JSON.stringify({ hookSpecificOutput: { hookEventName: "PostToolUse", additionalContext: text } });
}

if (process.argv[1] && path.resolve(process.argv[1]) === path.resolve(new URL(import.meta.url).pathname)) {
  try {
    const out = await handle(JSON.parse(await stdin()));
    if (out) process.stdout.write(out + "\n");
  } catch {}
}
