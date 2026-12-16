{ config, lib, pkgs, ... }:

# Codex, OpenCode and Antigravity, given what Claude Code has on this machine:
# its MCP servers, its skills and its instructions. Claude Code's config stays
# the one source (configs/claude, configs/claude-skills); this points the
# other agents at it, in each one's own terms.
#
#   MCP           Codex: the agent-mcp Paseo plugin adds the servers as each
#                 agent opens (configs/paseo, hosts/festie). OpenCode: the
#                 `mcp` of <dir>/opencode.json for each declared directory,
#                 which it finds from anywhere below. Antigravity: its one
#                 global mcp_config.json, every server behind
#                 `agent-mcp-run --scoped`.
#   skills        OpenCode reads .claude/skills itself. Codex and Antigravity
#                 get each skill linked where they look (below).
#   instructions  AGENTS.md beside each CLAUDE.md (configs/claude-skills).
#                 Codex reads them once, at start, from its project root down;
#                 Claude Code also loads a subdirectory's the moment it works
#                 there. A Codex hook does the same (agentContextHook below).
#   memory        Claude Code's own, for Codex: the agent-context Paseo plugin.
#   settings      Codex's, merged into its own config.toml (codexSettings below).
#
# A bearer token never lands in any of these files: whatever needs one runs
# the same pass-backed helper Claude Code does, when the server starts.
let
  cfg = config.programs.agentToolchain;

  # Written by configs/claude, from the inventory Claude Code is configured by.
  inventory = "${config.xdg.configHome}/agent-mcp/inventory.json";

  launcher = pkgs.writeShellApplication {
    name = "agent-mcp-run";
    runtimeInputs = with pkgs; [ coreutils jq mcp-proxy ];
    text = builtins.readFile ./agent-mcp-run.sh;
  };
  launcherBin = "${launcher}/bin/agent-mcp-run";

  # Codex's PostToolUse hook: after each tool call, the CLAUDE.md,
  # .claude/CLAUDE.md or AGENTS.md of the directories it reached, each once per
  # session, as Claude Code loads them. The code lives with the agent-context
  # plugin, which also trusts the hook when Paseo starts: Codex runs a hook
  # from the user's config only once trusted, and Paseo has no prompt for it.
  # The command is the profile's link, not a store path, so the definition
  # (and Codex's trust in it) stays the same from one generation to the next.
  agentContextHook = pkgs.writeShellApplication {
    name = "agent-context-hook";
    text = ''
      export NODE_COMPILE_CACHE="''${XDG_CACHE_HOME:-$HOME/.cache}/agent-context/node-compile-cache"
      exec ${pkgs.nodejs}/bin/node --no-warnings ${../paseo/plugins/agent-context}/server/codex-hook.ts
    '';
  };
  codexHooks = {
    description = "dotfiles configs/agents: what Claude Code loads by itself, for Codex";
    hooks.PostToolUse = [{
      hooks = [{
        type = "command";
        command = "${config.home.profileDirectory}/bin/agent-context-hook";
        timeout = 10;
        # agent-context trusts the hooks whose status starts with its name.
        statusMessage = "agent-context: project instructions";
        # Whole CLAUDE.md files, not a preview spilled to disk.
        additionalContextLimit = 20000;
      }];
    }];
  };

  # Codex's settings, in its config file rather than as `-c` flags on the
  # command Paseo runs: Paseo takes a launch with -c for a separate profile and
  # leaves its account out of the usage panel. A codex started in a terminal
  # gets them too.
  codexSettings = pkgs.writeText "codex-settings.json" (builtins.toJSON {
    # Instructions and skills are read from the project root down to the
    # session's directory. The root is the nearest directory holding
    # .agents-root (below: ~/personal, ~/work), so a session in a repository
    # under them still gets their AGENTS.md and skills, as Claude Code does; a
    # repository's own CLAUDE.md is read where it has no AGENTS.md.
    project_root_markers = [ ".agents-root" ];
    project_doc_fallback_filenames = [ "CLAUDE.md" ];
    # As Claude runs Opus at max. The model stays Codex's own default for the
    # account, its newest, so a release needs no change here. Paseo reads both
    # from here, and the apps preselect them.
    model_reasoning_effort = "max";
  });
  codexConfigMerge = pkgs.writers.writePython3 "codex-config-merge"
    { libraries = [ pkgs.python3Packages.tomlkit ]; flakeIgnore = [ "E501" ]; }
    (builtins.readFile ./codex-config-merge.py);
in
{
  options.programs.agentToolchain.enable = lib.mkEnableOption
    "Claude Code's MCP servers, skills and instructions for Codex, OpenCode and Antigravity";

  config = lib.mkIf cfg.enable {
    home.packages = [ launcher agentContextHook ];
    home.file.".codex/hooks.json".text = builtins.toJSON codexHooks;

    home.activation.agentToolchain = lib.hm.dag.entryAfter
      # linkGeneration explicitly: home-manager breaks ties by name, and
      # without it this entry, and the agent-smith clone it waits for, sorted
      # before the relink, so a failing clone left every link pointing into
      # the previous image's store, and this read stale links.
      [ "linkGeneration" "writeProjectLocalMcpServers" "syncPrivateSkills" "syncClaudeDocs" ]
      ''
        JQ="${pkgs.jq}/bin/jq"
        INVENTORY="${inventory}"
        MANAGED="$HOME/.cache/agent-toolchain-managed-links"

        # merge_json <file> <update> <fresh> <value>: applies a jq update with
        # $v bound to the value, or writes the fresh document where the file is
        # missing or empty. One jq cannot parse (OpenCode and agy both accept
        # comments) is left as it was, and said so.
        merge_json() {
          if [ -s "$1" ]; then
            if "$JQ" --argjson v "$4" "$2" "$1" >"$1.tmp"; then
              mv "$1.tmp" "$1"
            else
              rm -f "$1.tmp"
              echo "agent toolchain: could not parse $1, so left it as it was" >&2
            fi
          else
            "$JQ" -n --argjson v "$4" "$3" >"$1"
          fi
        }

        if [ ! -f "$INVENTORY" ]; then
          echo "agent toolchain: no MCP inventory at $INVENTORY, so no MCP servers for Codex, OpenCode or Antigravity" >&2
        else
          # OpenCode: replaced wholesale, like Claude Code's .mcp.json.
          while IFS= read -r dir; do
            mkdir -p "$dir"
            if servers="$("$JQ" -c --arg dir "$dir" --arg launcher "${launcherBin}" -f ${./opencode-mcp.jq} "$INVENTORY")"; then
              merge_json "$dir/opencode.json" '.mcp = $v' '{"$schema": "https://opencode.ai/config.json", mcp: $v}' "$servers"
            fi
          done < <("$JQ" -r '.projectLocal[].path' "$INVENTORY")

          # Antigravity.
          mkdir -p "$HOME/.gemini/config"
          if servers="$("$JQ" -c --arg launcher "${launcherBin}" -f ${./antigravity-mcp.jq} "$INVENTORY")"; then
            merge_json "$HOME/.gemini/config/mcp_config.json" '.mcpServers = $v' '{mcpServers: $v}' "$servers"
          fi

          # Codex looks for instructions and skills from a project's root down
          # to the session's directory, the root being the nearest directory
          # with a marker, and never above it. Marking the top declared
          # directories (~/personal, ~/work; project_root_markers in
          # codexSettings names the marker) lets a session in a repository
          # below ~/work still read ~/work's AGENTS.md and skills, as Claude
          # Code does.
          while IFS= read -r root; do
            touch "$root/.agents-root"
          done < <("$JQ" -r '
            [.projectLocal[].path] as $all
            | $all[] as $p
            | select(any($all[]; . as $q | $p != $q and ($p | startswith($q + "/"))) | not)
            | $p' "$INVENTORY")
        fi

        # Codex's settings. A config.toml it could not read is left as it is.
        ${codexConfigMerge} "$HOME/.codex/config.toml" ${codexSettings} \
          || echo "agent toolchain: could not set Codex's settings in ~/.codex/config.toml" >&2

        # Skills. OpenCode reads every .claude/skills from a session's directory
        # up to /, so it needs nothing. Codex and Antigravity read neither
        # ~/.claude/skills nor <dir>/.claude/skills, so each skill there is
        # linked into the directories they do read: ~/.agents/skills and
        # ~/.gemini/config/skills for Claude Code's user skills, and
        # <dir>/.agents/skills beside each <dir>/.claude/skills that agent-smith
        # installs into. A link points at the directory holding the skill's real
        # SKILL.md: Codex skips a SKILL.md that is itself a link, which is how
        # home-manager installs dotfiles' own skills.
        if [ -f "$MANAGED" ]; then
          while IFS= read -r link; do
            if [ -L "$link" ]; then rm -f "$link"; fi
          done <"$MANAGED"
        fi
        mkdir -p "$(dirname "$MANAGED")"
        : >"$MANAGED"

        # link_skill <skill dir> <link>: a link at <link> to the directory
        # holding the skill's real SKILL.md. A real file or directory there is
        # not this one's to replace, and a link made earlier in this run is a
        # skill that already won the name; any other link is replaced.
        link_skill() {
          if [ -L "$2" ]; then
            if grep -qxF -- "$2" "$MANAGED"; then return 0; fi
          elif [ -e "$2" ]; then
            return 0
          fi
          ln -sfn "$(dirname "$(readlink -f "$1/SKILL.md")")" "$2"
          echo "$2" >>"$MANAGED"
        }

        # The claude.ai accounts signed in on this machine, as <org>_<account>:
        # the names of their folders of synced skills. Claude Code reads only
        # the signed-in account's folder; one of an account no longer signed in
        # is left out. None known means every folder counts.
        ACCOUNTS="$(for f in "$HOME/.claude.json" "$HOME"/.claude-*/.claude.json; do
          if [ -f "$f" ]; then
            "$JQ" -r '.oauthAccount // {} | select(.organizationUuid and .accountUuid) | "\(.organizationUuid)_\(.accountUuid)"' "$f" 2>/dev/null || true
          fi
        done | sort -u)"

        # mirror_skills <from> <to>...
        mirror_skills() {
          local from="$1" to skill bucket grouped
          shift
          [ -d "$from" ] || return 0
          for to in "$@"; do
            mkdir -p "$to"
            for skill in "$from"/*; do
              if [ -f "$skill/SKILL.md" ]; then link_skill "$skill" "$to/$(basename "$skill")"; fi
            done
            # Then the grouping directories: the claude.ai synced skills keep a
            # folder per account (synced/<account>/<skill>), and Claude Code
            # reads only the signed-in account's. Linking the whole tree made
            # Codex list every skill once per account, so each is linked once,
            # from the most recently synced account that has it, and never in
            # place of a skill above.
            for skill in "$from"/*/; do
              [ -f "$skill/SKILL.md" ] && continue
              while IFS= read -r bucket; do
                if [ -n "$ACCOUNTS" ] && ! grep -qxF -- "$(basename "$bucket")" <<<"$ACCOUNTS"; then continue; fi
                for grouped in "$bucket"*/; do
                  if [ -f "$grouped/SKILL.md" ]; then link_skill "$grouped" "$to/$(basename "$grouped")"; fi
                done
              done < <(ls -dt -- "$skill"*/ 2>/dev/null)
            done
          done
        }

        mirror_skills "$HOME/.claude/skills" "$HOME/.agents/skills" "$HOME/.gemini/config/skills"
        if [ -f "$HOME/.cache/agent-smith-managed-links" ]; then
          while IFS= read -r skills; do
            case "$skills" in
              "$HOME/.claude/skills") ;;
              */.claude/skills) mirror_skills "$skills" "''${skills%/.claude/skills}/.agents/skills" ;;
            esac
          done < <(sed 's|/[^/]*$||' "$HOME/.cache/agent-smith-managed-links" | sort -u)
        fi
      '';
  };
}
