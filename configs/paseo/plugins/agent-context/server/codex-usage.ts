// Codex's usage and sign-in, kept in a file for nightwatch (the status page).
//
// The account switcher (seamless-claude-accounts) keeps the Claude accounts'
// usage in a cache file; a small prober in the cluster reads that and shows it,
// and never calls Anthropic itself. This keeps the same kind of file for Codex,
// so both read the same way:
//
//   { signedIn, checkedAt, plan, fiveHour: { percent, resetsAt }, week: {...}, fetchedAt }
//
// The numbers are Codex's own answer (account/rateLimits/read), given with the
// login it has and renews. The file holds no token and no name: its directory
// is mounted, read-only, into another pod.
import { mkdir, readFile, rename, writeFile } from "node:fs/promises";
import path from "node:path";
import { withAppServer } from "./codex-app-server.ts";

export interface UsageWindow {
  percent: number;
  resetsAt: string;
}

export interface CodexUsage {
  signedIn: boolean;
  /** When Codex last said whether it is signed in. */
  checkedAt: string;
  plan?: string | null;
  fiveHour?: UsageWindow;
  week?: UsageWindow;
  /** When the windows were read. Older than checkedAt once the login is gone. */
  fetchedAt?: string;
}

// Codex's two ways of saying the login is no good: there is none, or OpenAI
// refuses it and it cannot be renewed. Anything else (a network error, a
// timeout, a 5xx) says nothing about the login.
const SIGNED_OUT = /authentication required|could not be refreshed|sign in again|\b401\b|unauthorized/i;

const DAY_MINUTES = 24 * 60;

// The windows by their length, not by Codex's order: a plan may report only a
// weekly one, and then it comes first. One it does not report stays out.
export function windowsOf(rateLimits: unknown, now: number): Pick<CodexUsage, "fiveHour" | "week"> {
  const out: Pick<CodexUsage, "fiveHour" | "week"> = {};
  const limits = (rateLimits ?? {}) as Record<string, unknown>;
  for (const slot of ["primary", "secondary"]) {
    const w = limits[slot] as { usedPercent?: unknown; windowDurationMins?: unknown; resetsAt?: unknown } | null | undefined;
    if (!w || typeof w.usedPercent !== "number" || typeof w.windowDurationMins !== "number") continue;
    const name = w.windowDurationMins <= DAY_MINUTES ? "fiveHour" : w.windowDurationMins >= 6 * DAY_MINUTES ? "week" : null;
    if (!name || out[name]) continue;
    // A window nobody has used yet can come without a reset: it starts with the next turn.
    const resetsAt = typeof w.resetsAt === "number" ? w.resetsAt * 1000 : now + w.windowDurationMins * 60_000;
    out[name] = { percent: w.usedPercent, resetsAt: new Date(resetsAt).toISOString() };
  }
  return out;
}

async function previous(file: string): Promise<Partial<CodexUsage>> {
  try {
    const value = JSON.parse(await readFile(file, "utf8"));
    return typeof value === "object" && value !== null ? value : {};
  } catch {
    return {};
  }
}

// Asks Codex once and writes what it says. Throws, leaving the file as it was,
// when Codex could not be asked: the reader goes by the file's own times.
export async function refreshUsage(options: {
  codex: string;
  file: string;
  env?: NodeJS.ProcessEnv;
  now?: () => number;
  timeoutMs?: number;
}): Promise<CodexUsage> {
  const now = options.now ?? Date.now;
  let usage: CodexUsage;
  try {
    usage = await withAppServer(options.codex, options.env ?? process.env, options.timeoutMs ?? 30_000, async (request) => {
      const { account } = (await request("account/read", { refreshToken: false })) as { account?: { type?: string } | null };
      if (!account) throw new Error("authentication required: Codex is signed out");
      const at = new Date(now()).toISOString();
      // An API key has no plan windows; it is signed in all the same.
      if (account.type !== "chatgpt") return { signedIn: true, checkedAt: at, plan: null };
      const { rateLimits } = (await request("account/rateLimits/read", {})) as { rateLimits?: { planType?: string | null } | null };
      return { signedIn: true, checkedAt: at, plan: rateLimits?.planType ?? null, ...windowsOf(rateLimits, now()), fetchedAt: at };
    });
  } catch (error) {
    if (!SIGNED_OUT.test(error instanceof Error ? error.message : String(error))) throw error;
    usage = { ...(await previous(options.file)), signedIn: false, checkedAt: new Date(now()).toISOString() };
  }
  const dir = path.dirname(options.file);
  await mkdir(dir, { recursive: true, mode: 0o700 });
  const temp = path.join(dir, `.usage.${process.pid}.tmp`);
  await writeFile(temp, JSON.stringify(usage), { mode: 0o600 });
  await rename(temp, options.file);
  return usage;
}

// Keeps the file fresh while the plugin runs: first after a pause (everything
// starts at once when the daemon does), then every few minutes. Says what it
// sees only when that changes. Returns the way to stop it.
export function reportUsage(options: {
  codex: string;
  file: string;
  env?: NodeJS.ProcessEnv;
  firstMs?: number;
  everyMs?: number;
  log?: (line: string) => void;
}): () => void {
  const log = options.log ?? ((line) => console.log(line));
  let said = "";
  let timer: NodeJS.Timeout | undefined;
  let stopped = false;
  const say = (line: string) => {
    if (line !== said) log(`[agent-context] Codex usage: ${line}`);
    said = line;
  };
  const tick = async () => {
    try {
      const usage = await refreshUsage(options);
      say(usage.signedIn ? "read" : "Codex is signed out; run `codex login`");
    } catch (error) {
      say(`could not be read (${(error instanceof Error ? error.message : String(error)).split("\n")[0].slice(0, 160)})`);
    }
    if (!stopped) timer = setTimeout(tick, options.everyMs ?? 5 * 60_000);
  };
  timer = setTimeout(tick, options.firstMs ?? 45_000);
  return () => {
    stopped = true;
    clearTimeout(timer);
  };
}
