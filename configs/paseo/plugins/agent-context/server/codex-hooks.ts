// Codex runs a hook from the user's config only once someone has trusted it:
// Codex records a hash of the hook's definition in config.toml
// (hooks.state.<key>.trusted_hash), and its TUI asks on first sight. Paseo has
// no such prompt, so a declared hook would never run there. This trusts our
// own hooks, and only those (they carry OUR_STATUS in their statusMessage),
// through Codex's own app-server API: hooks/list reports each hook's key and
// current hash, and config/batchWrite records the trust, exactly as the TUI
// does when a person approves a hook. Codex computes every hash itself.
import { spawn } from "node:child_process";

export const OUR_STATUS = "agent-context";

interface HookMetadata {
  key: string;
  currentHash: string;
  trustStatus: "managed" | "untrusted" | "trusted" | "modified";
  statusMessage?: string | null;
  eventName?: string;
}

// One request/response exchange with `codex app-server` over stdio (JSON lines).
async function withAppServer<T>(
  codex: string,
  env: NodeJS.ProcessEnv,
  timeoutMs: number,
  work: (request: (method: string, params: unknown) => Promise<unknown>) => Promise<T>,
): Promise<T> {
  const child = spawn(codex, ["app-server"], { env, stdio: ["pipe", "pipe", "ignore"] });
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

// Trusts every hook of ours that Codex reports as untrusted or modified (a
// changed definition), for sessions in cwd. Returns what it did, for the log.
export async function trustOwnHooks(options: {
  codex: string;
  cwd: string;
  env?: NodeJS.ProcessEnv;
  timeoutMs?: number;
}): Promise<{ trusted: string[]; alreadyTrusted: number }> {
  return withAppServer(options.codex, options.env ?? process.env, options.timeoutMs ?? 20_000, async (request) => {
    const listed = (await request("hooks/list", { cwds: [options.cwd] })) as { data?: { hooks?: HookMetadata[] }[] };
    const ours = (listed.data ?? [])
      .flatMap((entry) => entry.hooks ?? [])
      .filter((hook) => (hook.statusMessage ?? "").startsWith(OUR_STATUS));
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
    return {
      trusted: toTrust.map((hook) => `${hook.eventName ?? "?"} ${hook.key}`),
      alreadyTrusted: ours.length - toTrust.length,
    };
  });
}
