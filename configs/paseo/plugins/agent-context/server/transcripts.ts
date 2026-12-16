// A chat's earlier sessions, after Paseo moved it to another provider.
//
// Paseo keeps one chat across a provider switch, but each provider keeps its
// own session, and the new one starts with only a condensed tail of the old
// (the last 80 timeline rows, tool calls as one-liners, no output). The old
// transcripts stay on disk; this finds them and renders them, so the agent
// now in the chat can look up exactly what happened before it arrived.
import { readdir, readFile, stat } from "node:fs/promises";
import path from "node:path";

export interface Session {
  provider: string;
  sessionId: string;
}

export interface Located extends Session {
  file: string | null;
  bytes: number;
}

export interface Entry {
  n: number;
  at: string | null;
  kind: "user" | "assistant" | "tool" | "result" | "summary" | "marker";
  text: string;
}

// The sessions this chat ran in before the one opening now, oldest first.
// Paseo's record of the chat (<paseoHome>/agents/<dir>/<id>.json) lists them
// in previousSessions; during a switch, the record still holds the session
// being left behind, under its own provider.
export async function earlierSessions(paseoHome: string, agentId: string, openingProvider: string): Promise<Session[]> {
  const record = await readRecord(paseoHome, agentId);
  if (!record) return [];
  const sessions: Session[] = [];
  const add = (handle: unknown) => {
    if (typeof handle !== "object" || handle === null) return;
    const { provider, sessionId } = handle as Record<string, unknown>;
    if (typeof provider !== "string" || typeof sessionId !== "string" || !sessionId) return;
    if (!sessions.some((s) => s.provider === provider && s.sessionId === sessionId)) sessions.push({ provider, sessionId });
  };
  if (Array.isArray(record.previousSessions)) record.previousSessions.forEach(add);
  // On a resume the record's session is the one opening, so it is not earlier.
  if (record.provider !== openingProvider) add(record.persistence);
  return sessions;
}

async function readRecord(paseoHome: string, agentId: string): Promise<Record<string, unknown> | null> {
  if (!/^[A-Za-z0-9_-]+$/.test(agentId)) return null;
  const agents = path.join(paseoHome, "agents");
  let dirs: string[];
  try {
    dirs = await readdir(agents);
  } catch {
    return null;
  }
  for (const dir of dirs) {
    try {
      return JSON.parse(await readFile(path.join(agents, dir, `${agentId}.json`), "utf8"));
    } catch {}
  }
  return null;
}

// Where each provider writes a session's transcript: Claude Code under
// ~/.claude/projects/<cwd slug>/<id>.jsonl, Codex under
// ~/.codex/sessions/YYYY/MM/DD/rollout-<time>-<id>.jsonl (or archived_sessions).
export async function locate(session: Session, dirs: { claudeDir: string; codexHome: string }): Promise<Located> {
  let file: string | null = null;
  if (session.provider === "claude") {
    file = await firstExisting(
      (await listDirs(path.join(dirs.claudeDir, "projects"))).map((d) => path.join(d, `${session.sessionId}.jsonl`)),
    );
  } else if (session.provider === "codex") {
    const suffix = `-${session.sessionId}.jsonl`;
    const roots = [path.join(dirs.codexHome, "sessions"), path.join(dirs.codexHome, "archived_sessions")];
    for (const root of roots) {
      file = await findFile(root, (name) => name.startsWith("rollout-") && name.endsWith(suffix), 3);
      if (file) break;
    }
  }
  let bytes = 0;
  if (file) bytes = (await stat(file)).size;
  return { ...session, file, bytes };
}

async function listDirs(dir: string): Promise<string[]> {
  try {
    return (await readdir(dir, { withFileTypes: true })).filter((e) => e.isDirectory() || e.isSymbolicLink()).map((e) => path.join(dir, e.name));
  } catch {
    return [];
  }
}

async function firstExisting(files: string[]): Promise<string | null> {
  for (const file of files) {
    try {
      if ((await stat(file)).isFile()) return file;
    } catch {}
  }
  return null;
}

// Newest dated folders first: a session being switched away from is usually recent.
async function findFile(dir: string, match: (name: string) => boolean, depth: number): Promise<string | null> {
  let entries;
  try {
    entries = await readdir(dir, { withFileTypes: true });
  } catch {
    return null;
  }
  for (const e of entries) if (e.isFile() && match(e.name)) return path.join(dir, e.name);
  if (depth === 0) return null;
  const subdirs = entries.filter((e) => e.isDirectory()).map((e) => e.name).sort().reverse();
  for (const sub of subdirs) {
    const found = await findFile(path.join(dir, sub), match, depth - 1);
    if (found) return found;
  }
  return null;
}

export function providerName(provider: string): string {
  return provider === "claude" ? "Claude Code" : provider === "codex" ? "Codex" : provider;
}

// ---- Parsing. Both formats are JSON lines; anything unrecognised is skipped.

function textOf(content: unknown): string {
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  return content
    .map((block) => {
      if (typeof block === "string") return block;
      if (typeof block !== "object" || block === null) return "";
      const b = block as Record<string, unknown>;
      if (typeof b.text === "string") return b.text;
      if (b.type === "image" || b.type === "input_image") return "[image]";
      return "";
    })
    .filter(Boolean)
    .join("\n");
}

function compactJson(value: unknown): string {
  if (typeof value === "string") {
    try {
      return JSON.stringify(JSON.parse(value));
    } catch {
      return value;
    }
  }
  return JSON.stringify(value) ?? "";
}

function lines(raw: string): Record<string, unknown>[] {
  const out: Record<string, unknown>[] = [];
  for (const line of raw.split("\n")) {
    if (!line.trim()) continue;
    try {
      const value = JSON.parse(line);
      if (typeof value === "object" && value !== null) out.push(value);
    } catch {}
  }
  return out;
}

// Claude Code: user/assistant lines carry Anthropic message content (text,
// tool_use, tool_result, thinking). Sub-agent lines (isSidechain), injected
// meta lines and bookkeeping records are skipped; a compaction is a
// compact_boundary marker followed by the summary Claude carried forward.
export function parseClaude(raw: string): Entry[] {
  const entries: Entry[] = [];
  const toolNames = new Map<string, string>();
  const push = (kind: Entry["kind"], text: string, at: unknown) => {
    if (text.trim()) entries.push({ n: entries.length + 1, at: typeof at === "string" ? at : null, kind, text: text.trim() });
  };
  for (const line of lines(raw)) {
    if (line.isSidechain === true) continue;
    const at = line.timestamp;
    if (line.type === "system" && line.subtype === "compact_boundary") {
      push("marker", "[Claude Code compacted the conversation here]", at);
      continue;
    }
    if (line.type !== "user" && line.type !== "assistant") continue;
    const message = line.message as Record<string, unknown> | undefined;
    if (!message) continue;
    if (line.type === "user" && line.isCompactSummary === true) {
      push("summary", textOf(message.content), at);
      continue;
    }
    if (line.isMeta === true) continue;
    const content = message.content;
    if (typeof content === "string") {
      push(line.type === "user" ? "user" : "assistant", content, at);
      continue;
    }
    if (!Array.isArray(content)) continue;
    for (const block of content as Record<string, unknown>[]) {
      if (block.type === "text" && typeof block.text === "string") {
        push(line.type === "user" ? "user" : "assistant", block.text, at);
      } else if (block.type === "image" && line.type === "user") {
        push("user", "[image]", at);
      } else if (block.type === "tool_use") {
        const name = String(block.name ?? "tool");
        if (typeof block.id === "string") toolNames.set(block.id, name);
        push("tool", `${name} ${compactJson(block.input)}`, at);
      } else if (block.type === "tool_result") {
        const name = typeof block.tool_use_id === "string" ? toolNames.get(block.tool_use_id) : undefined;
        const prefix = `${name ? `${name} ` : ""}${block.is_error === true ? "error" : "result"}: `;
        push("result", prefix + textOf(block.content), at);
      }
    }
  }
  return entries;
}

// What Codex itself puts in a thread as user/developer messages (instructions,
// environment, skills), as opposed to what a person typed.
const CODEX_INJECTED = /^\s*(# AGENTS\.md instructions|<(environment_context|user_instructions|skills_instructions|permissions instructions|collaboration_mode|turn_aborted|user_shell_command|INSTRUCTIONS)\b)/;

// Codex: rollout lines are {timestamp, type, payload}; response_item payloads
// are Responses API items (message, function_call, function_call_output,
// custom_tool_call, ...), and a compaction is a "compacted" line.
export function parseCodex(raw: string): Entry[] {
  const entries: Entry[] = [];
  const toolNames = new Map<string, string>();
  const push = (kind: Entry["kind"], text: string, at: unknown) => {
    if (text.trim()) entries.push({ n: entries.length + 1, at: typeof at === "string" ? at : null, kind, text: text.trim() });
  };
  for (const line of lines(raw)) {
    const at = line.timestamp;
    const p = (line.payload ?? {}) as Record<string, unknown>;
    if (line.type === "compacted") {
      push("marker", "[Codex compacted the conversation here]", at);
      if (typeof p.message === "string") push("summary", p.message, at);
      continue;
    }
    if (line.type !== "response_item") continue;
    switch (p.type) {
      case "message": {
        const text = textOf(p.content);
        if (p.role === "user" && !CODEX_INJECTED.test(text)) push("user", text, at);
        if (p.role === "assistant") push("assistant", text, at);
        break;
      }
      case "function_call":
      case "custom_tool_call": {
        const name = String(p.name ?? "tool");
        if (typeof p.call_id === "string") toolNames.set(p.call_id, name);
        push("tool", `${name} ${p.type === "function_call" ? compactJson(p.arguments) : String(p.input ?? "")}`, at);
        break;
      }
      case "local_shell_call": {
        const action = (p.action ?? {}) as Record<string, unknown>;
        if (typeof p.call_id === "string") toolNames.set(p.call_id, "shell");
        push("tool", `shell ${compactJson(action.command)}`, at);
        break;
      }
      case "web_search_call":
        push("tool", `web_search ${compactJson(p.action)}`, at);
        break;
      case "function_call_output":
      case "custom_tool_call_output": {
        const name = typeof p.call_id === "string" ? toolNames.get(p.call_id) : undefined;
        const output = p.output;
        const text = typeof output === "string" ? output : textOf((output as Record<string, unknown>)?.content ?? output);
        push("result", `${name ? `${name} ` : ""}result: ${text}`, at);
        break;
      }
    }
  }
  return entries;
}

export function parse(provider: string, raw: string): Entry[] {
  return provider === "claude" ? parseClaude(raw) : provider === "codex" ? parseCodex(raw) : [];
}

// ---- Rendering, sized for a model's context.

const LIMITS: Record<Entry["kind"], number> = { user: 4000, assistant: 3000, summary: 20000, marker: 200, tool: 600, result: 800 };

function clip(text: string, max: number): string {
  if (text.length <= max) return text;
  const head = Math.ceil(max * 0.7);
  return `${text.slice(0, head)}\n[… ${text.length - max} more characters; ask for this entry in full …]\n${text.slice(-(max - head))}`;
}

export function render(entry: Entry, full = false): string {
  const when = entry.at ? ` ${entry.at.replace(/\.\d+Z$/, "Z")}` : "";
  return `#${entry.n} [${entry.kind}]${when}\n${full ? entry.text : clip(entry.text, LIMITS[entry.kind])}`;
}

export interface View {
  entry?: number;
  query?: string;
  from?: number;
  limit?: number;
}

export const OUTPUT_CAP_CHARS = 60_000;

export function view(entries: Entry[], options: View): string {
  if (entries.length === 0) return "(this transcript holds no conversation)";
  if (options.entry !== undefined) {
    const entry = entries.find((e) => e.n === options.entry);
    return entry ? clip(render(entry, true), 100_000) : `(no entry #${options.entry}; entries run from #1 to #${entries.length})`;
  }
  const limit = Math.max(1, Math.min(options.limit ?? 40, 200));
  let picked: Entry[];
  let matches = 0;
  if (options.query) {
    const q = options.query.toLowerCase();
    const hits = entries.filter((e) => e.text.toLowerCase().includes(q));
    matches = hits.length;
    if (hits.length === 0) return `(no entry mentions "${options.query}")`;
    const chosen = options.from !== undefined ? hits.filter((e) => e.n >= options.from!).slice(0, limit) : hits.slice(-limit);
    // A tool call and its output belong together: a hit on either shows both.
    const keep = new Set<number>();
    for (const hit of chosen) {
      keep.add(hit.n);
      const i = hit.n - 1;
      if (hit.kind === "tool" && entries[i + 1]?.kind === "result") keep.add(hit.n + 1);
      if (hit.kind === "result" && entries[i - 1]?.kind === "tool") keep.add(hit.n - 1);
    }
    picked = entries.filter((e) => keep.has(e.n));
  } else if (options.from !== undefined) {
    picked = entries.filter((e) => e.n >= options.from!).slice(0, limit);
  } else {
    picked = entries.slice(-limit);
  }
  const out: string[] = [];
  let size = 0;
  for (const entry of picked) {
    const text = render(entry);
    if (size + text.length > OUTPUT_CAP_CHARS) {
      out.push(`[output capped; continue with from: ${entry.n}]`);
      break;
    }
    out.push(text);
    size += text.length;
  }
  const first = picked[0]?.n ?? 0;
  const last = picked[picked.length - 1]?.n ?? 0;
  const header = options.query
    ? `${matches} entries mention "${options.query}" (with each tool call's output alongside); ${entries.length} entries in all`
    : `entries #${first}–#${last} of ${entries.length}`;
  return `${header}\n\n${out.join("\n\n")}`;
}
