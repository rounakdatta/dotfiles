// A chat's earlier sessions, after Paseo moved it to another provider.
//
// Paseo keeps one chat across a provider switch, but each provider keeps its
// own session, and the new one starts with only a condensed tail of the old
// (the last 80 timeline rows, tool calls as one-liners, no output). The old
// transcripts stay on disk; this finds them and renders them, so the agent
// now in the chat can look up exactly what happened before it arrived.
import { createReadStream } from "node:fs";
import { readdir, readFile, stat } from "node:fs/promises";
import path from "node:path";
import { createInterface } from "node:readline";

export interface Session {
  provider: string;
  sessionId: string;
}

export interface Located extends Session {
  file: string | null;
  bytes: number;
  mtimeMs: number;
}

export interface Entry {
  n: number;
  at: string | null;
  kind: "user" | "assistant" | "tool" | "result" | "summary" | "marker";
  text: string;
  /** The tool call a tool or result entry belongs to. */
  call?: string;
}

// Paseo agent ids and provider session ids: no path separators, no dots.
const ID = /^[A-Za-z0-9_-]+$/;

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
    if (typeof provider !== "string" || typeof sessionId !== "string" || !ID.test(sessionId)) return;
    if (!sessions.some((s) => s.provider === provider && s.sessionId === sessionId)) sessions.push({ provider, sessionId });
  };
  if (Array.isArray(record.previousSessions)) record.previousSessions.forEach(add);
  // On a resume the record's session is the one opening, so it is not earlier.
  if (record.provider !== openingProvider) add(record.persistence);
  return sessions;
}

async function readRecord(paseoHome: string, agentId: string): Promise<Record<string, unknown> | null> {
  if (!ID.test(agentId)) return null;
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
  if (ID.test(session.sessionId) && session.provider === "claude") {
    file = await firstExisting(
      (await listDirs(path.join(dirs.claudeDir, "projects"))).map((d) => path.join(d, `${session.sessionId}.jsonl`)),
    );
  } else if (ID.test(session.sessionId) && session.provider === "codex") {
    const suffix = `-${session.sessionId}.jsonl`;
    for (const root of [path.join(dirs.codexHome, "sessions"), path.join(dirs.codexHome, "archived_sessions")]) {
      file = await findFile(root, (name) => name.startsWith("rollout-") && name.endsWith(suffix), 3);
      if (file) break;
    }
  }
  let bytes = 0;
  let mtimeMs = 0;
  if (file) ({ size: bytes, mtimeMs } = await stat(file));
  return { ...session, file, bytes, mtimeMs };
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

// ---- Parsing, one JSON line at a time; anything unrecognised is skipped.

// What is kept of one entry. Transcripts reach hundreds of MB (mostly request
// copies and file reads); no single entry needs more than this to be useful.
export const KEEP_CHARS = 120_000;

function keep(text: string): string {
  return text.length <= KEEP_CHARS ? text : `${text.slice(0, KEEP_CHARS)}\n[… ${text.length - KEEP_CHARS} more characters not kept]`;
}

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

type Push = (kind: Entry["kind"], text: string, at: unknown, call?: unknown) => void;

function collector(): { entries: Entry[]; push: Push } {
  const entries: Entry[] = [];
  const push: Push = (kind, text, at, call) => {
    if (!text.trim()) return;
    entries.push({
      n: entries.length + 1,
      at: typeof at === "string" ? at : null,
      kind,
      text: keep(text.trim()),
      ...(typeof call === "string" && call ? { call } : {}),
    });
  };
  return { entries, push };
}

// Claude Code: user/assistant lines carry Anthropic message content (text,
// tool_use, tool_result, thinking). A message typed while a turn runs is an
// attachment of type queued_command. Sub-agent lines (isSidechain), injected
// meta lines and bookkeeping records are skipped; a compaction is a
// compact_boundary marker followed by the summary Claude carried forward.
function claudeLine(push: Push, toolNames: Map<string, string>, line: Record<string, unknown>): void {
  if (line.isSidechain === true) return;
  const at = line.timestamp;
  if (line.type === "system" && line.subtype === "compact_boundary") {
    push("marker", "[Claude Code compacted the conversation here]", at);
    return;
  }
  if (line.type === "attachment") {
    const a = line.attachment as Record<string, unknown> | undefined;
    if (a?.type === "queued_command" && (a.commandMode === undefined || a.commandMode === "prompt")) push("user", textOf(a.prompt), at);
    return;
  }
  if (line.type !== "user" && line.type !== "assistant") return;
  const message = line.message as Record<string, unknown> | undefined;
  if (!message || typeof message !== "object") return;
  if (line.type === "user" && line.isCompactSummary === true) {
    push("summary", textOf(message.content), at);
    return;
  }
  if (line.isMeta === true) return;
  const content = message.content;
  if (typeof content === "string") {
    push(line.type === "user" ? "user" : "assistant", content, at);
    return;
  }
  if (!Array.isArray(content)) return;
  for (const block of content) {
    if (typeof block !== "object" || block === null) continue;
    const b = block as Record<string, unknown>;
    if (b.type === "text" && typeof b.text === "string") {
      push(line.type === "user" ? "user" : "assistant", b.text, at);
    } else if (b.type === "image" && line.type === "user") {
      push("user", "[image]", at);
    } else if (b.type === "tool_use") {
      const name = String(b.name ?? "tool");
      if (typeof b.id === "string") toolNames.set(b.id, name);
      push("tool", `${name} ${compactJson(b.input)}`, at, b.id);
    } else if (b.type === "tool_result") {
      const name = typeof b.tool_use_id === "string" ? toolNames.get(b.tool_use_id) : undefined;
      push("result", `${name ? `${name} ` : ""}${b.is_error === true ? "error" : "result"}: ${textOf(b.content)}`, at, b.tool_use_id);
    }
  }
}

// What Codex itself puts in a thread as user/developer messages (instructions,
// environment, skills), as opposed to what a person typed.
const CODEX_INJECTED = /^\s*(# AGENTS\.md instructions|<(environment_context|user_instructions|skills_instructions|permissions instructions|collaboration_mode|turn_aborted|user_shell_command|INSTRUCTIONS)\b)/;

// Codex: rollout lines are {timestamp, type, payload}; response_item payloads
// are Responses API items (message, function_call, function_call_output,
// custom_tool_call, ...), and a compaction is a "compacted" line.
function codexLine(push: Push, toolNames: Map<string, string>, line: Record<string, unknown>): void {
  const at = line.timestamp;
  const p = (line.payload ?? {}) as Record<string, unknown>;
  if (typeof p !== "object" || p === null) return;
  if (line.type === "compacted") {
    push("marker", "[Codex compacted the conversation here]", at);
    if (typeof p.message === "string") push("summary", p.message, at);
    return;
  }
  if (line.type !== "response_item") return;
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
      push("tool", `${name} ${p.type === "function_call" ? compactJson(p.arguments) : String(p.input ?? "")}`, at, p.call_id);
      break;
    }
    case "local_shell_call": {
      const action = (p.action ?? {}) as Record<string, unknown>;
      if (typeof p.call_id === "string") toolNames.set(p.call_id, "shell");
      push("tool", `shell ${compactJson(action.command)}`, at, p.call_id);
      break;
    }
    case "web_search_call":
      push("tool", `web_search ${compactJson(p.action)}`, at);
      break;
    case "function_call_output":
    case "custom_tool_call_output": {
      const name = typeof p.call_id === "string" ? toolNames.get(p.call_id) : undefined;
      const output = p.output;
      const text = typeof output === "string" ? output : textOf((output as Record<string, unknown> | null)?.content ?? output);
      push("result", `${name ? `${name} ` : ""}result: ${text}`, at, p.call_id);
      break;
    }
  }
}

function parser(provider: string): { entries: Entry[]; feed: (line: string) => void } {
  const { entries, push } = collector();
  const toolNames = new Map<string, string>();
  const handle = provider === "claude" ? claudeLine : provider === "codex" ? codexLine : null;
  return {
    entries,
    feed: (text) => {
      if (!handle || !text.trim()) return;
      let value: unknown;
      try {
        value = JSON.parse(text);
      } catch {
        return;
      }
      if (typeof value === "object" && value !== null && !Array.isArray(value)) handle(push, toolNames, value as Record<string, unknown>);
    },
  };
}

export function parse(provider: string, raw: string): Entry[] {
  const p = parser(provider);
  for (const line of raw.split("\n")) p.feed(line);
  return p.entries;
}
export const parseClaude = (raw: string) => parse("claude", raw);
export const parseCodex = (raw: string) => parse("codex", raw);

// Streams the file, so a transcript of hundreds of MB is never held whole, and
// keeps the last two results while the file is unchanged.
const cache = new Map<string, { size: number; mtimeMs: number; entries: Entry[] }>();

export async function parseFile(provider: string, file: string): Promise<Entry[]> {
  const { size, mtimeMs } = await stat(file);
  const hit = cache.get(file);
  if (hit && hit.size === size && hit.mtimeMs === mtimeMs) return hit.entries;
  const p = parser(provider);
  const lines = createInterface({ input: createReadStream(file, { encoding: "utf8" }), crlfDelay: Infinity });
  for await (const line of lines) p.feed(line);
  cache.delete(file);
  cache.set(file, { size, mtimeMs, entries: p.entries });
  while (cache.size > 2) cache.delete(cache.keys().next().value!);
  return p.entries;
}

// ---- Rendering, sized for a model's context.

const LIMITS: Record<Entry["kind"], number> = { user: 4000, assistant: 3000, summary: 20000, marker: 200, tool: 600, result: 800 };
const FULL_CHARS = 100_000;

function clip(entry: Entry, max: number, full: boolean): string {
  const text = entry.text;
  if (text.length <= max) return text;
  const head = Math.ceil(max * 0.7);
  const note = full ? `[… ${text.length - max} more characters not shown]` : `[… ${text.length - max} more characters; read this entry in full with entry: ${entry.n}]`;
  return `${text.slice(0, head)}\n${note}\n${text.slice(-(max - head))}`;
}

export function render(entry: Entry, full = false): string {
  const when = entry.at ? ` ${entry.at.replace(/\.\d+Z$/, "Z")}` : "";
  return `#${entry.n} [${entry.kind}]${when}\n${clip(entry, full ? FULL_CHARS : LIMITS[entry.kind], full)}`;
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
  const span = `entries run from #1 to #${entries.length}`;
  if (options.entry !== undefined) {
    const entry = entries[options.entry - 1];
    return entry ? render(entry, true) : `(no entry #${options.entry}; ${span})`;
  }
  if (options.from !== undefined && options.from > entries.length) return `(no entries from #${options.from}; ${span})`;
  const limit = Math.max(1, Math.min(options.limit ?? 40, 200));
  let picked: Entry[];
  let matches = 0;
  if (options.query) {
    const q = options.query.toLowerCase();
    const hits = entries.filter((e) => e.text.toLowerCase().includes(q));
    matches = hits.length;
    if (hits.length === 0) return `(no entry mentions "${options.query}")`;
    const chosen = options.from !== undefined ? hits.filter((e) => e.n >= options.from!).slice(0, limit) : hits.slice(-limit);
    if (chosen.length === 0) return `(no entry mentions "${options.query}" from #${options.from}; the last one is #${hits[hits.length - 1].n})`;
    // A tool call and its output belong together: a hit on either shows both,
    // matched by call id, so parallel calls never borrow each other's output.
    const calls = new Set(chosen.map((e) => e.call).filter((c): c is string => Boolean(c)));
    const keep = new Set(chosen.map((e) => e.n));
    if (calls.size > 0) for (const e of entries) if (e.call && calls.has(e.call)) keep.add(e.n);
    picked = entries.filter((e) => keep.has(e.n));
  } else if (options.from !== undefined) {
    picked = entries.slice(options.from - 1, options.from - 1 + limit);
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
  const header = options.query
    ? `${matches} entries mention "${options.query}" (each tool call shown with its output); ${entries.length} entries in all`
    : `entries #${picked[0].n}–#${picked[picked.length - 1].n} of ${entries.length}`;
  return `${header}\n\n${out.join("\n\n")}`;
}

// ---- The earlier sessions as the agent sees them: numbered from the most
// recent, as 1, the same in the instructions and in the tool.

export function listSessions(sessions: Located[]): string {
  return sessions
    .map((s, i) => {
      const where = s.file ? `${s.file} (${(s.bytes / 1_048_576).toFixed(1)} MB)` : "transcript not found on this machine";
      return `- session ${sessions.length - i}${i === sessions.length - 1 ? " (the most recent)" : ""}: ${providerName(s.provider)} ${s.sessionId}, ${where}`;
    })
    .reverse()
    .join("\n");
}

export async function readEarlier(sessions: Located[], input: View & { session?: number }): Promise<{ text: string; isError?: boolean }> {
  if (sessions.length === 0) return { text: "This chat has no earlier session on another agent.", isError: true };
  let session: Located | undefined;
  if (input.session !== undefined) {
    session = sessions[sessions.length - input.session];
    if (!session) return { text: `This chat has ${sessions.length} earlier session(s): ask for session 1 (the most recent) to ${sessions.length}.`, isError: true };
  } else {
    session = [...sessions].reverse().find((s) => s.file) ?? sessions[sessions.length - 1];
  }
  if (!session.file) return { text: `The ${providerName(session.provider)} transcript of session ${session.sessionId} is not on this machine.`, isError: true };
  const n = sessions.length - sessions.indexOf(session);
  const header = `Session ${n}: ${providerName(session.provider)} ${session.sessionId} (${session.file})`;
  return { text: `${header}\n${view(await parseFile(session.provider, session.file), input)}` };
}
