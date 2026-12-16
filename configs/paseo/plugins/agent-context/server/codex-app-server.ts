// Codex's own API, `codex app-server`: JSON lines over stdio. What it answers
// comes from the login and the configuration Codex itself uses, so nothing
// here reads a token or parses a config file.
import { spawn } from "node:child_process";

// One request/response exchange with `codex app-server` over stdio (JSON lines).
export async function withAppServer<T>(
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
