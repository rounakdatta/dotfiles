// What a Claude Code chat knows on this machine, given to the other agents
// Paseo runs, so a chat can move between Claude Code and Codex and lose
// nothing (configs/agents covers MCP servers, skills and instructions):
//
//   - Codex gets Claude Code's memory for its project: how to read and write
//     it, and the MEMORY.md index Claude Code loads (memory.ts).
//   - Codex is told how the notes, skills and memories, written for Claude
//     Code, name things in its terms.
//   - After a provider switch, the agent now in the chat (either one) is told
//     the chat ran elsewhere before, and gets a tool that reads those earlier
//     transcripts in full (transcripts.ts). Paseo itself hands over only a
//     condensed tail.
//
// All of it goes in as instructions appended for each session open; nothing is
// written into Codex's or Claude Code's own configuration.
import { homedir } from "node:os";
import path from "node:path";
import { readFile } from "node:fs/promises";
import { z } from "zod";
import { defineAgentTool, type PluginServerContext } from "@getpaseo/plugin/server";
import { memorySection } from "./server/memory.ts";
import { earlierSessions, locate, parse, providerName, view, type Located } from "./server/transcripts.ts";

const HOME = homedir();
const CLAUDE_DIR = path.join(HOME, ".claude");
const CODEX_HOME = process.env.CODEX_HOME || path.join(HOME, ".codex");
const PASEO_HOME = process.env.PASEO_HOME || path.join(HOME, ".paseo");

// Claude Code has its own memory; these get Claude Code's.
const MEMORY_PROVIDERS = new Set(["codex"]);

const CLAUDE_TERMS = `# Notes written for Claude Code

Your instructions, skills and memories were mostly written for Claude Code, which works on this machine too. Read its terms as yours:
- Bash: your shell tool. Read, Write, Edit: read files with the shell, change them with your patch or file tools.
- Agent, subagents, "spawn a (Sonnet) agent": Paseo's create_agent tool (in the paseo MCP server), or do the work yourself.
- WebSearch, WebFetch: your web search tool, or curl.
- Skill, "use the <name> skill": that skill's SKILL.md (they are in your skills list); open it and follow it.
- mcp__<server>__<tool>: tool <tool> of MCP server <server>, in your tools.
- CLAUDE.md: the same instructions you get as AGENTS.md. ~/.claude/projects/<slug>/memory: the shared memory described above.
- ToolSearch, Monitor, ScheduleWakeup, TodoWrite, EnterWorktree: Claude Code mechanics with no counterpart needed; use your own tools for the same ends.`;

function earlierSection(sessions: Located[]): string {
  const list = sessions
    .map((s, i) => {
      const where = s.file ? `${s.file} (${(s.bytes / 1_048_576).toFixed(1)} MB)` : "transcript not found on this machine";
      return `${i + 1}. ${providerName(s.provider)}, session ${s.sessionId}: ${where}`;
    })
    .join("\n");
  return `# Earlier in this chat

This Paseo chat ran on another agent before you. Its earlier sessions, oldest first:
${list}

With your first message Paseo gave you only a condensed tail of that history: the last 80 steps, tool calls as one-liners, no output. When you need more (what the user asked early on, a command's exact output, a file as it was then, why something was decided), read the transcript with the earlier_transcript tool rather than guessing or redoing the work: no arguments shows its latest part, \`query\` searches it, \`entry\` shows one entry in full, \`from\` pages through it.`;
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
    session: z.number().int().min(1).optional().describe("Which earlier session: 1 is the most recent (the default), 2 the one before it."),
    query: z.string().min(1).optional().describe("Show only entries containing this text (case-insensitive)."),
    entry: z.number().int().min(1).optional().describe("Show this one entry (#n) in full, untruncated."),
    from: z.number().int().min(1).optional().describe("Start at entry #n and read forward (with query: the first matches from #n)."),
    limit: z.number().int().min(1).max(200).optional().describe("How many entries to show (default 40)."),
  }),
  async execute(input, { agent }) {
    const sessions = await located(agent.id, agent.provider);
    if (sessions.length === 0) return { text: "This chat has no earlier session on another agent.", isError: true };
    const index = (input.session ?? 1) - 1;
    const session = sessions[sessions.length - 1 - index];
    if (!session) return { text: `This chat has ${sessions.length} earlier session(s); ask for session 1 to ${sessions.length}.`, isError: true };
    if (!session.file) return { text: `The ${providerName(session.provider)} transcript of session ${session.sessionId} is not on this machine.`, isError: true };
    const entries = parse(session.provider, await readFile(session.file, "utf8"));
    const header = `${providerName(session.provider)} session ${session.sessionId} (${session.file})`;
    return { text: `${header}\n${view(entries, input)}` };
  },
});

export default function contribute(server: PluginServerContext) {
  // Never throws: a failing agent.open.before hook stops the agent opening, so
  // the worst case here is a session without the extra context, and the log
  // says why.
  return server.addHook("agent.open.before", async ({ request }) => {
    if (request.purpose !== "interactive" || !request.capabilities?.appendSystemPrompt) return request;
    const added: string[] = [];
    const sections: string[] = [];
    try {
      if (MEMORY_PROVIDERS.has(request.provider)) {
        sections.push(await memorySection(request.cwd, CLAUDE_DIR), CLAUDE_TERMS);
        added.push("memory");
      }
    } catch (error) {
      console.error(`[agent-context] no memory for ${request.agentId} in ${request.cwd}: ${String(error)}`);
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
}
