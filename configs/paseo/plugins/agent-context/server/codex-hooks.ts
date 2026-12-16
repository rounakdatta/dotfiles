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
import { readFile, realpath } from "node:fs/promises";
import path from "node:path";
import { withAppServer } from "./codex-app-server.ts";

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
