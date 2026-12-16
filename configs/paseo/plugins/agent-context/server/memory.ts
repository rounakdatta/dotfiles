// Claude Code's auto-memory, made readable and writable by the other agents.
//
// Claude Code keeps one memory folder per project: ~/.claude/projects/<slug>/memory,
// where the project is the repository's main checkout (so subdirectories and
// worktrees share it) or, outside git, the working directory itself. It loads
// that folder's MEMORY.md index into every session and opens the files it
// points at when they are relevant. Everything here reproduces that, so a
// Codex session in a directory sees exactly the memories a Claude session
// there would, and saves new ones where Claude will find them.
import { execFile } from "node:child_process";
import { mkdir, readFile } from "node:fs/promises";
import path from "node:path";
import { promisify } from "node:util";

const run = promisify(execFile);

// Claude Code's own name for a project folder (its sanitizer, read from the
// 2.1.x binary): every character but a letter or digit becomes "-", and a name
// longer than 200 characters keeps 200 and gains a hash of the full path.
export function projectSlug(root: string): string {
  const slug = root.replace(/[^a-zA-Z0-9]/g, "-");
  if (slug.length <= 200) return slug;
  let hash = 0;
  for (let i = 0; i < root.length; i++) hash = ((hash << 5) - hash + root.charCodeAt(i)) | 0;
  return `${slug.slice(0, 200)}-${Math.abs(hash).toString(36)}`;
}

// The repository's main checkout when cwd is inside one (a worktree's memory
// is its repository's), else cwd as given.
export async function memoryRoot(cwd: string): Promise<string> {
  try {
    const { stdout } = await run("git", ["-C", cwd, "rev-parse", "--path-format=absolute", "--git-common-dir", "--show-toplevel"], {
      timeout: 5_000,
    });
    const [commonDir, topLevel] = stdout.trim().split("\n");
    if (commonDir && path.basename(commonDir) === ".git") return path.dirname(commonDir);
    if (topLevel) return topLevel; // a submodule, or a repository whose git dir lives elsewhere
  } catch {}
  return cwd;
}

export function memoryDir(claudeDir: string, root: string): string {
  return path.join(claudeDir, "projects", projectSlug(root), "memory");
}

// Claude Code loads the whole index here (99 lines, 20 KB on this machine).
// The cap only keeps a runaway index from crowding the context out.
export const INDEX_CAP_CHARS = 40_000;

export function memoryInstructions(dir: string, index: string | null): string {
  const lines = [
    "# Memory",
    "",
    `You have a persistent, file-based memory at \`${dir}/\`, shared with Claude Code: it is the memory Claude Code keeps for this project, and what you save there is what Claude Code will remember too. Read and write it with your shell and file tools.`,
    "",
    "Each memory is one Markdown file holding one fact, with this frontmatter:",
    "",
    "```markdown",
    "---",
    "name: <short-kebab-case-slug, also the file name without .md>",
    "description: <one-line summary, used to decide relevance during recall>",
    "metadata:",
    "  type: user | feedback | project | reference",
    "---",
    "",
    "<the fact; for feedback and project memories, follow with **Why:** and **How to apply:** lines.>",
    "```",
    "",
    "Types: `user` is who the user is (role, expertise, preferences); `feedback` is guidance the user gave on how to work, corrections and confirmed approaches alike, with the reason; `project` is ongoing work, goals or constraints that the code and git history do not record (write absolute dates, never relative ones); `reference` is a pointer to an outside resource (a URL, a dashboard, a ticket).",
    "",
    "In a body, link a related memory as `[[its-name]]`; a link to a memory not written yet is fine.",
    "",
    "After writing a memory, add a one-line pointer to it in `MEMORY.md` in the same folder, in the form `- [Title](file.md) — hook`. MEMORY.md is the index loaded into every session (yours and Claude Code's): one line per memory, no frontmatter, never the memory's content itself.",
    "",
    "Before saving, look for an existing memory that already covers the point and update it rather than adding a duplicate; delete a memory that turns out to be wrong. Do not save what the repository already records (code structure, past fixes, git history, CLAUDE.md or AGENTS.md) or what only matters to the current conversation.",
    "",
    "When the index below points at something relevant to the task, open that file before acting on it. Memories reflect what was true when they were written: if one names a file, function, flag or version, check that it still holds before relying on it.",
  ];
  if (index === null || index.trim() === "") {
    lines.push("", "The memory index (MEMORY.md) is empty so far.");
  } else {
    const cut = index.lastIndexOf("\n", INDEX_CAP_CHARS);
    const text = index.length > INDEX_CAP_CHARS ? index.slice(0, cut > 0 ? cut : INDEX_CAP_CHARS) : index;
    lines.push("", `## The memory index (${dir}/MEMORY.md)`, "", text.trimEnd());
    if (text.length < index.length) lines.push("", `[The index continues in ${dir}/MEMORY.md; read the rest there.]`);
  }
  return lines.join("\n");
}

// The section for a session in cwd. Like Claude Code, it makes the folder, so
// "save a memory" never starts by finding it missing.
export async function memorySection(cwd: string, claudeDir: string): Promise<string> {
  const dir = memoryDir(claudeDir, await memoryRoot(cwd));
  await mkdir(dir, { recursive: true });
  let index: string | null = null;
  try {
    index = await readFile(path.join(dir, "MEMORY.md"), "utf8");
  } catch {}
  return memoryInstructions(dir, index);
}
