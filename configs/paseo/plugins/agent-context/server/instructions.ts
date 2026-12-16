// Project instructions below the working directory, the way Claude Code reads them.
//
// Claude Code loads the CLAUDE.md files from the working directory up at start,
// and a subdirectory's CLAUDE.md (or .claude/CLAUDE.md) the moment it reads or
// edits a file there. Codex reads AGENTS.md (or CLAUDE.md, configured as its
// fallback) from its project root down to the working directory, once, at
// start. So a Codex session started in ~/work that goes on to work in
// ~/work/byoc never sees byoc's instructions. Codex's PostToolUse hook
// (codex-hook.ts) closes that: after each tool call it finds the instruction
// files on the way from the session's directory to whatever the call touched,
// and hands the new ones to the model, once per session.
import { readFile, realpath, stat } from "node:fs/promises";
import path from "node:path";

// Per directory, in the order Claude Code reads them; AGENTS.md is Codex's own
// name for the same file (here usually a link to CLAUDE.md, read once).
const NAMES = ["CLAUDE.md", path.join(".claude", "CLAUDE.md"), "AGENTS.md"];
const FILE_CAP_CHARS = 40_000;

function inside(child: string, parent: string): boolean {
  const relative = path.relative(parent, child);
  return relative !== "" && !relative.startsWith("..") && !path.isAbsolute(relative);
}

// Every path-looking word in a tool call's input: apply_patch headers, and
// tokens with a slash in commands and arguments, resolved against the
// directory the call ran in. A word that names nothing on disk costs a stat.
export function pathsIn(input: unknown, workdir: string): string[] {
  const words = new Set<string>();
  const cds = new Set<string>();
  const visit = (value: unknown) => {
    if (typeof value === "string") {
      for (const m of value.matchAll(/^\*\*\* (?:Add|Update|Delete) File: (.+)$|^\*\*\* Move to: (.+)$/gm)) words.add((m[1] ?? m[2]).trim());
      // a/b, ./a, /a/b, ~/a, and a directory named with a trailing slash (a/)
      for (const m of value.matchAll(/(?:^|[\s'"`=:(,;|&<>])((?:~\/|\.{1,2}\/|\/)?[\w.@%+~-]+(?:\/[\w.@%+~-]+)*\/?)(?=$|[\s'"`;|&)<>,:])/g)) {
        if (m[1].includes("/")) words.add(m[1]);
      }
      // `cd dir`: the directory itself, and what follows is relative to it.
      for (const m of value.matchAll(/(?:^|[\s;&|(])cd\s+(?:--\s+)?([^\s;&|)'"`<>]+)/g)) cds.add(m[1]);
    } else if (Array.isArray(value)) value.forEach(visit);
    else if (value && typeof value === "object") Object.values(value).forEach(visit);
  };
  visit(input);
  const home = process.env.HOME ?? "";
  const absolute = (word: string, base: string) => (word.startsWith("~/") ? path.join(home, word.slice(2)) : path.resolve(base, word));
  const bases = [workdir, ...[...cds].map((dir) => absolute(dir, workdir))];
  const out = new Set<string>(bases.slice(1));
  for (const word of words) for (const base of bases) out.add(absolute(word, base));
  return [...out];
}

async function kind(p: string): Promise<"file" | "dir" | null> {
  try {
    const s = await stat(p);
    return s.isDirectory() ? "dir" : s.isFile() ? "file" : null;
  } catch {
    return null;
  }
}

// The instruction files in the directories strictly below root, down to and
// including each target's directory, nearest the root first.
export async function instructionFilesFor(root: string, targets: string[]): Promise<string[]> {
  const dirs = new Set<string>();
  for (const target of targets) {
    const k = await kind(target);
    if (!k) continue;
    let dir = k === "dir" ? target : path.dirname(target);
    while (inside(dir, root)) {
      dirs.add(dir);
      dir = path.dirname(dir);
    }
  }
  const files: string[] = [];
  const seen = new Set<string>();
  for (const dir of [...dirs].sort((a, b) => a.split(path.sep).length - b.split(path.sep).length || a.localeCompare(b))) {
    for (const name of NAMES) {
      const file = path.join(dir, name);
      if ((await kind(file)) !== "file") continue;
      const real = await realpath(file);
      if (seen.has(real)) continue;
      seen.add(real);
      files.push(file);
    }
  }
  return files;
}

export async function instructionsText(files: string[], why: string): Promise<string> {
  const parts: string[] = [];
  for (const file of files) {
    let text = await readFile(file, "utf8");
    if (text.length > FILE_CAP_CHARS) text = `${text.slice(0, FILE_CAP_CHARS)}\n[… truncated; read ${file} for the rest]`;
    parts.push(`Contents of ${file} (project instructions for ${path.dirname(file.endsWith(path.join(".claude", "CLAUDE.md")) ? path.dirname(file) : file)}, ${why}):\n\n${text.trimEnd()}`);
  }
  return parts.join("\n\n");
}

// What Codex's own loader misses at start. It reads one file per directory
// (AGENTS.md, else CLAUDE.md) from its project root, the nearest directory
// holding the marker, down to the working directory. Claude Code reads
// .claude/CLAUDE.md there too, and CLAUDE.md even beside a different AGENTS.md.
export async function startupFiles(cwd: string, marker = ".agents-root"): Promise<string[]> {
  let root = cwd;
  for (let dir = cwd; ; dir = path.dirname(dir)) {
    if ((await kind(path.join(dir, marker))) === "file") {
      root = dir;
      break;
    }
    if (path.dirname(dir) === dir) break;
  }
  const dirs: string[] = [];
  for (let dir = cwd; ; dir = path.dirname(dir)) {
    dirs.unshift(dir);
    if (dir === root || path.dirname(dir) === dir) break;
  }
  const files: string[] = [];
  for (const dir of dirs) {
    const claude = path.join(dir, "CLAUDE.md");
    const agents = path.join(dir, "AGENTS.md");
    if ((await kind(claude)) === "file" && (await kind(agents)) === "file" && (await realpath(claude)) !== (await realpath(agents))) files.push(claude);
    const nested = path.join(dir, ".claude", "CLAUDE.md");
    if ((await kind(nested)) === "file") files.push(nested);
  }
  return files;
}
