// Codex runs a hook from the user's config only once someone has trusted it:
// Codex records a hash of the hook's definition in config.toml
// (hooks.state.<key>.trusted_hash), and its TUI asks on first sight. Paseo has
// no such prompt, so a declared hook would never run there. This trusts our
// own hook, and nothing else, through Codex's own app-server API: hooks/list
// reports each hook's key and current hash, and config/batchWrite records the
// trust, exactly as the TUI does when a person approves a hook. Codex
// computes every hash itself.
//
// "Ours" is narrow: a user-level PostToolUse hook from ~/.codex/hooks.json
// (the file configs/agents declares) with our exact status message, and only
// while that file declares nothing but our command. A changed file, or a hook
// anywhere else, is left for a person to review.
import { spawn } from "node:child_process";
import { readFile, realpath } from "node:fs/promises";
import path from "node:path";

export const OUR_STATUS = "agent-context: project instructions";
// configs/agents points the hook at the profile's link (home.profileDirectory,
// ~/.nix-profile for a standalone home-manager).
export const ourCommand = (home: string) => path.join(home, ".nix-profile", "bin", "agent-context-hook");

interface HookMetadata {
  key: string;
  currentHash: string;
  trustStatus: "managed" | "untrusted" | "trusted" | "modified";
  statusMessage?: string | null;
  eventName?: string;
  source?: string;
  sourcePath?: string;
}

// The declared file must hold only our handler: our helper's command (as
// written, or any path to the same file: home-manager may spell the profile
// either way), with our status message.
export async function declaresOnlyOurHook(hooksFile: string, command: string): Promise<boolean> {
  let declared: { hooks?: Record<string, { matcher?: string; hooks?: { type?: string; command?: string; statusMessage?: string }[] }[]> };
  try {
    declared = JSON.parse(await readFile(hooksFile, "utf8"));
  } catch {
    return false;
  }
  const handlers = Object.entries(declared.hooks ?? {}).flatMap(([event, groups]) =>
    (Array.isArray(groups) ? groups : []).flatMap((group) => (group.hooks ?? []).map((handler) => ({ event, handler }))),
  );
  if (handlers.length === 0) return false;
  const resolved = async (p: string) => realpath(p).catch(() => null);
  const want = await resolved(command);
  for (const { event, handler } of handlers) {
    if (event !== "PostToolUse" || handler.type !== "command" || handler.statusMessage !== OUR_STATUS || typeof handler.command !== "string") return false;
    if (handler.command === command) continue;
    if (!path.isAbsolute(handler.command) || want === null || (await resolved(handler.command)) !== want) return false;
  }
  return true;
}

// One request/response exchange with `codex app-server` over stdio (JSON lines).
async function withAppServer<T>(
  codex: string,
  env: NodeJS.ProcessEnv,
  timeoutMs: number,
  work: (request: (method: string, params: unknown) => Promise<unknown>) => Promise<T>,
): Promise<T> {
  const child = spawn(codex, ["app-server"], { env, stdio: ["pipe", "pipe", "ignore"] });
  // A child that exits early turns the next write into EPIPE: an unhandled
  // 'error' there would take the whole plugin down with it.
  child.stdin.on("error", () => {});
  child.stdout.on("error", () => {});
  const pending = new Map<number, { resolve: (v: unknown) => void; reject: (e: Error) => void }>();
  let buffer = "";
  let nextId = 1;
  child.stdout.setEncoding("utf8");
  child.stdout.on("data", (chunk: string) => {
    buffer += chunk;
    let newline: number;
    while ((newline = buffer.indexOf("\n")) >= 0) {
      const line = buffer.slice(0, newline);
      buffer = buffer.slice(newline + 1);
      let message: { id?: number; result?: unknown; error?: { message?: string } };
      try {
        message = JSON.parse(line);
      } catch {
        continue;
      }
      const waiter = typeof message.id === "number" ? pending.get(message.id) : undefined;
      if (!waiter) continue;
      pending.delete(message.id!);
      if (message.error) waiter.reject(new Error(message.error.message ?? "app-server error"));
      else waiter.resolve(message.result);
    }
  });
  const exited = new Promise<never>((_, reject) => {
    child.on("error", reject);
    child.on("exit", (code) => reject(new Error(`codex app-server exited (${code})`)));
  });
  exited.catch(() => {});
  const request = (method: string, params: unknown) =>
    new Promise<unknown>((resolve, reject) => {
      const id = nextId++;
      pending.set(id, { resolve, reject });
      child.stdin.write(JSON.stringify({ id, method, params }) + "\n");
    });
  let timer: NodeJS.Timeout | undefined;
  const timeout = new Promise<never>((_, reject) => {
    timer = setTimeout(() => reject(new Error(`codex app-server did not answer within ${timeoutMs} ms`)), timeoutMs);
  });
  try {
    return await Promise.race([
      (async () => {
        await request("initialize", { clientInfo: { name: "agent-context", version: "1" } });
        child.stdin.write(JSON.stringify({ method: "initialized" }) + "\n");
        return work(request);
      })(),
      exited,
      timeout,
    ]);
  } finally {
    clearTimeout(timer);
    child.kill("SIGTERM");
  }
}

// Trusts our hook if Codex reports it untrusted or modified. Returns what it
// did, for the log.
export async function trustOwnHooks(options: {
  codex: string;
  codexHome: string;
  cwd: string;
  /** The command our hook must run; by default the profile's agent-context-hook. */
  command?: string;
  env?: NodeJS.ProcessEnv;
  timeoutMs?: number;
}): Promise<{ trusted: string[]; alreadyTrusted: number; refused?: string }> {
  const hooksFile = path.join(options.codexHome, "hooks.json");
  if (!(await declaresOnlyOurHook(hooksFile, options.command ?? ourCommand(process.env.HOME ?? "")))) {
    return { trusted: [], alreadyTrusted: 0, refused: `${hooksFile} declares more than our hook` };
  }
  return withAppServer(options.codex, options.env ?? process.env, options.timeoutMs ?? 20_000, async (request) => {
    const listed = (await request("hooks/list", { cwds: [options.cwd] })) as { data?: { hooks?: HookMetadata[] }[] };
    const ours = (listed.data ?? [])
      .flatMap((entry) => entry.hooks ?? [])
      .filter(
        (hook) =>
          hook.source === "user" &&
          hook.sourcePath === hooksFile &&
          hook.eventName === "postToolUse" &&
          hook.statusMessage === OUR_STATUS,
      );
    const toTrust = ours.filter((hook) => hook.trustStatus === "untrusted" || hook.trustStatus === "modified");
    if (toTrust.length > 0) {
      await request("config/batchWrite", {
        edits: [
          {
            keyPath: "hooks.state",
            mergeStrategy: "upsert",
            value: Object.fromEntries(toTrust.map((hook) => [hook.key, { trusted_hash: hook.currentHash }])),
          },
        ],
        reloadUserConfig: true,
      });
    }
    return { trusted: toTrust.map((hook) => hook.key), alreadyTrusted: ours.length - toTrust.length };
  });
}
