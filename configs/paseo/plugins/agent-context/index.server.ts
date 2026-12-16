// What a Claude Code chat knows on this machine, given to the other agents
// Paseo runs, so a chat can move between Claude Code and Codex and lose
// nothing (configs/agents covers MCP servers, skills and instructions):
//
//   - Codex gets Claude Code's memory for its project: how to read and write
//     it, and the MEMORY.md index Claude Code loads (server/memory.ts).
//   - Codex gets the project instructions its own loader skips and Claude
//     Code reads (.claude/CLAUDE.md), and a subdirectory's as soon as it
//     works there: that is a Codex hook (server/codex-hook.ts, declared in
//     configs/agents), which this plugin trusts at start (server/codex-hooks.ts).
//   - Codex is told how the notes, skills and memories, written for Claude
//     Code, name things in its terms.
//   - After a provider switch, the agent now in the chat (either one) is told
//     the chat ran elsewhere before, and gets a tool that reads those earlier
//     transcripts in full (server/transcripts.ts). Paseo itself hands over
//     only a condensed tail.
//   - Codex's usage and sign-in are kept in ~/.cache/codex-usage/usage.json,
//     where the status page reads them, as it does the Claude accounts' from
//     the account switcher's cache (server/codex-usage.ts).
//
// What the agents get goes in as instructions appended at each session open,
// plus that one hook; nothing else is written into Codex's or Claude Code's
// config.
import { access } from "node:fs/promises";
import { homedir } from "node:os";
import path from "node:path";
import { z } from "zod";
import { defineAgentTool, type PluginServerContext } from "@getpaseo/plugin/server";
import { trustOwnHooks } from "./server/codex-hooks.ts";
import { reportUsage } from "./server/codex-usage.ts";
import { instructionsText, startupFiles } from "./server/instructions.ts";
import { memorySection } from "./server/memory.ts";
import { earlierSessions, listSessions, locate, readEarlier, type Located } from "./server/transcripts.ts";

const HOME = homedir();
const CLAUDE_DIR = path.join(HOME, ".claude");
const CODEX_HOME = process.env.CODEX_HOME || path.join(HOME, ".codex");
const PASEO_HOME = process.env.PASEO_HOME || path.join(HOME, ".paseo");
const USAGE_FILE = path.join(HOME, ".cache", "codex-usage", "usage.json");

// Claude Code has its own memory and instructions; these get Claude Code's.
const CODEX_LIKE = new Set(["codex"]);

const CLAUDE_TERMS = `# Notes written for Claude Code

Your instructions, skills and memories were mostly written for Claude Code, which works on this machine too. Read its terms as yours:
- Bash: your shell tool. Read, Write, Edit: read files with the shell, change them with your patch or file tools.
- Agent, subagents, "spawn a (Sonnet) agent": Paseo's create_agent tool (in the paseo MCP server), or do the work yourself.
- WebSearch, WebFetch: your web search tool, or curl.
- Skill, "use the <name> skill": that skill's SKILL.md (they are in your skills list); open it and follow it.
- mcp__<server>__<tool>: tool <tool> of MCP server <server>, in your tools.
- CLAUDE.md: the same kind of instructions as AGENTS.md. A subdirectory's CLAUDE.md, .claude/CLAUDE.md or AGENTS.md is handed to you when your tool calls first reach into it; follow it for work there, and if one has not arrived, read it yourself before you change anything in that directory.
- ~/.claude/projects/<slug>/memory: the shared memory described above.
- ToolSearch, Monitor, ScheduleWakeup, TodoWrite, EnterWorktree: Claude Code mechanics with no counterpart needed; use your own tools for the same ends.`;

function earlierSection(sessions: Located[]): string {
  return `# Earlier in this chat

This Paseo chat ran on another agent before you. Its earlier sessions, most recent first:
${listSessions(sessions)}

With your first message Paseo gave you only a condensed tail of that history: the last 80 steps, tool calls as one-liners, no output. When you need more (what the user asked early on, a command's exact output, a file as it was then, why something was decided), read the transcript with the earlier_transcript tool rather than guessing or redoing the work: no arguments shows the latest part of the most recent session, \`session\` picks another, \`query\` searches, \`entry\` shows one entry in full, \`from\` pages forward.`;
}

async function located(agentId: string, provider: string): Promise<Located[]> {
  const sessions = await earlierSessions(PASEO_HOME, agentId, provider);
  return Promise.all(sessions.map((s) => locate(s, { claudeDir: CLAUDE_DIR, codexHome: CODEX_HOME })));
}

const earlierTranscript = defineAgentTool({
  name: "earlier_transcript",
  title: "Read this chat's earlier transcript",
  description:
    "Reads the full transcript of this chat's earlier sessions, from before Paseo moved the chat to you from another agent (Claude Code or Codex): user messages, the agent's replies, tool calls and their output. With no arguments, the latest part of the most recent earlier session.",
  input: z.object({
    session: z.number().int().min(1).optional().describe("Which earlier session: 1 is the most recent (the default), 2 the one before it, as listed in your instructions."),
    query: z.string().min(1).optional().describe("Show only entries containing this text (case-insensitive), each tool call with its output."),
    entry: z.number().int().min(1).optional().describe("Show this one entry (#n) in full."),
    from: z.number().int().min(1).optional().describe("Start at entry #n and read forward (with query: the first matches from #n)."),
    limit: z.number().int().min(1).max(200).optional().describe("How many entries to show (default 40)."),
  }),
  async execute(input, { agent }) {
    return readEarlier(await located(agent.id, agent.provider), input);
  },
});

// Codex runs our hook (configs/agents puts it in ~/.codex/hooks.json) only
// once it is trusted; ask Codex to trust it, once per daemon start.
async function trustHooks(): Promise<void> {
  try {
    await access(path.join(CODEX_HOME, "hooks.json"));
  } catch {
    return;
  }
  try {
    const { trusted, alreadyTrusted, refused } = await trustOwnHooks({ codex: "codex", codexHome: CODEX_HOME, cwd: HOME });
    if (refused) console.error(`[agent-context] Codex hooks left for review: ${refused}`);
    else console.log(`[agent-context] Codex hooks: ${trusted.length ? `trusted ${trusted.join(", ")}` : "nothing new to trust"} (${alreadyTrusted} already trusted)`);
  } catch (error) {
    console.error(`[agent-context] could not trust the Codex hooks: ${String(error)}`);
  }
}

export default function contribute(server: PluginServerContext) {
  void trustHooks();
  const stopUsage = reportUsage({ codex: "codex", file: USAGE_FILE });
  // Never throws: a failing agent.open.before hook stops the agent opening, so
  // the worst case here is a session without the extra context, and the log
  // says why.
  const removeHook = server.addHook("agent.open.before", async ({ request }) => {
    if (request.purpose !== "interactive" || !request.capabilities?.appendSystemPrompt) return request;
    const added: string[] = [];
    const sections: string[] = [];
    if (CODEX_LIKE.has(request.provider)) {
      try {
        sections.push(await memorySection(request.cwd, CLAUDE_DIR), CLAUDE_TERMS);
        added.push("memory");
      } catch (error) {
        console.error(`[agent-context] no memory for ${request.agentId} in ${request.cwd}: ${String(error)}`);
      }
      try {
        const files = await startupFiles(request.cwd);
        if (files.length > 0) {
          sections.push(`# Project instructions\n\n${await instructionsText(files, "read at session start, as Claude Code does")}`);
          added.push(`${files.length} instruction file(s)`);
        }
      } catch (error) {
        console.error(`[agent-context] no project instructions for ${request.agentId} in ${request.cwd}: ${String(error)}`);
      }
    }
    try {
      const earlier = await located(request.agentId, request.provider);
      if (earlier.length > 0) {
        sections.push(earlierSection(earlier));
        if (request.capabilities?.tools) (request.tools ??= []).push(earlierTranscript);
        added.push(`${earlier.length} earlier session(s)`);
      }
    } catch (error) {
      console.error(`[agent-context] no earlier sessions for ${request.agentId}: ${String(error)}`);
    }
    if (sections.length > 0) {
      request.appendSystemPrompt = [...(request.appendSystemPrompt ?? []), ...sections];
      console.log(`[agent-context] ${request.provider} ${request.agentId} (${request.reason}) in ${request.cwd}: ${added.join(", ")}`);
    }
    return request;
  });
  return () => {
    stopUsage();
    removeHook();
  };
}
