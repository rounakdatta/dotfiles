{ config
, pkgs
, lib
, ...
}:
let
  homeDir = config.home.homeDirectory;
  isDarwin = pkgs.stdenv.hostPlatform.isDarwin;

  # Where the real Claude Code lives, before the wrapper below layers
  # hierarchical skills on top. On macOS this stays the Homebrew install, which
  # updates itself out of band on purpose. Linux (ninezeroes, and the festie
  # container) has no Homebrew, so it gets the Nix-provided build — pinned by
  # flake.lock, so bumping it is a lockfile bump. CLAUDE_REAL_BINARY still wins
  # over both.
  defaultClaudeBinary =
    if isDarwin
    then "/opt/homebrew/bin/claude"
    else "${pkgs.claude-code}/bin/claude";

  claudeWrapperScript = ''
    set -euo pipefail

    REAL_CLAUDE="''${CLAUDE_REAL_BINARY:-${defaultClaudeBinary}}"

    case "''${1:-}" in
      -h | --help | -v | --version | auth | auto-mode | doctor | install | mcp | plugin | plugins | setup-token | update | upgrade)
        exec "$REAL_CLAUDE" "$@"
        ;;
    esac

    for arg in "$@"; do
      case "$arg" in
        --bare)
          exec "$REAL_CLAUDE" "$@"
          ;;
      esac
    done

    if [ "''${CLAUDE_HIERARCHICAL_SKILLS_DISABLE:-}" = "1" ]; then
      exec "$REAL_CLAUDE" "$@"
    fi

    if [ ! -x "$REAL_CLAUDE" ]; then
      printf 'claude wrapper: real Claude binary not executable: %s\n' "$REAL_CLAUDE" >&2
      exit 127
    fi

    canonical_dir() {
      (
        cd "$1" 2>/dev/null && pwd -P
      )
    }

    HOME_REAL="$(canonical_dir "''${HOME:-.}" || printf '%s\n' "''${HOME:-}")"
    PWD_REAL="$(pwd -P)"

    ancestor_skill_dirs=()
    current="$PWD_REAL"

    while [ "$current" != "/" ]; do
      if [ -n "$HOME_REAL" ] && [ "$current" = "$HOME_REAL" ]; then
        break
      fi

      skill_dir="$current/.claude/skills"
      if [ -d "$skill_dir" ]; then
        ancestor_skill_dirs+=("$skill_dir")
      fi

      parent="$(dirname "$current")"
      if [ "$parent" = "$current" ]; then
        break
      fi
      current="$parent"
    done

    # Compute Claude's native project-scope reach so the wrapper supplies only
    # what's outside it. Claude reads <cwd>/.claude/skills/ unconditionally,
    # then walks up while each ancestor has CLAUDE.md, picking up each
    # ancestor's .claude/skills/. The wrapper plugin overlay handles only
    # the ancestors that fall *outside* this reach. Set
    # CLAUDE_HIERARCHICAL_SKILLS_NO_DEDUP=1 to disable and supply everything.
    declare -A claude_native_skill_dirs=()
    if [ "''${CLAUDE_HIERARCHICAL_SKILLS_NO_DEDUP:-}" != "1" ]; then
      if [ -d "$PWD_REAL/.claude/skills" ]; then
        claude_native_skill_dirs["$PWD_REAL/.claude/skills"]=1
      fi
      walk_current="$PWD_REAL"
      while [ "$walk_current" != "/" ]; do
        if [ ! -f "$walk_current/CLAUDE.md" ]; then
          break
        fi
        walk_parent="$(dirname "$walk_current")"
        if [ "$walk_parent" = "$walk_current" ]; then
          break
        fi
        if [ -n "$HOME_REAL" ] && [ "$walk_parent" = "$HOME_REAL" ]; then
          break
        fi
        if [ -d "$walk_parent/.claude/skills" ]; then
          claude_native_skill_dirs["$walk_parent/.claude/skills"]=1
        fi
        walk_current="$walk_parent"
      done
    fi

    filtered_skill_dirs=()
    for d in "''${ancestor_skill_dirs[@]}"; do
      if [ -z "''${claude_native_skill_dirs[$d]+x}" ]; then
        filtered_skill_dirs+=("$d")
      fi
    done
    ancestor_skill_dirs=()
    if [ "''${#filtered_skill_dirs[@]}" -gt 0 ]; then
      ancestor_skill_dirs=("''${filtered_skill_dirs[@]}")
    fi

    if [ "''${#ancestor_skill_dirs[@]}" -eq 0 ]; then
      if [ "''${CLAUDE_HIERARCHICAL_SKILLS_PRINT:-}" = "1" ]; then
        printf 'real=%s\n' "$REAL_CLAUDE"
        printf 'overlay=\n'
        printf 'skills=0\n'
        printf 'argv:'
        printf ' %q' "$REAL_CLAUDE" "$@"
        printf '\n'
        exit 0
      fi
      exec "$REAL_CLAUDE" "$@"
    fi

    overlay_hash="$(printf '%s' "$PWD_REAL" | sha256sum | cut -d ' ' -f 1 | cut -c 1-16)"
    overlay_parent="$HOME/.cache/claude-skill-overlays"
    overlay_root="$overlay_parent/$overlay_hash.$$"
    overlay_skills="$overlay_root/skills"
    plugin_manifest="$overlay_root/.claude-plugin/plugin.json"

    mkdir -p "$overlay_parent"
    # Best-effort prune of orphaned per-session overlays older than a week.
    find "$overlay_parent" -mindepth 1 -maxdepth 1 -type d -mtime +7 -exec rm -rf {} + 2>/dev/null || true

    mkdir -p "$overlay_skills"
    mkdir -p "$(dirname "$plugin_manifest")"
    printf '%s\n' \
      '{' \
      '  "name": "hierarchical-skills",' \
      '  "version": "0.1.0",' \
      '  "author": {' \
      '    "name": "dotfiles"' \
      '  },' \
      '  "description": "Session-only inherited skills assembled by the dotfiles Claude wrapper"' \
      '}' > "$plugin_manifest"

    declare -A seen_skills=()
    selected_count=0

    shopt -s nullglob
    for skill_dir in "''${ancestor_skill_dirs[@]}"; do
      for skill_path in "$skill_dir"/*; do
        [ -d "$skill_path" ] || [ -L "$skill_path" ] || continue
        [ -f "$skill_path/SKILL.md" ] || continue

        skill_name="$(basename "$skill_path")"
        if [ -n "''${seen_skills[$skill_name]+x}" ]; then
          continue
        fi

        target="$overlay_skills/$skill_name"
        ln -sfn "$(realpath "$skill_path")" "$target"
        seen_skills["$skill_name"]=1
        selected_count=$((selected_count + 1))
      done
    done
    shopt -u nullglob

    if [ "$selected_count" -eq 0 ]; then
      rm -rf "$overlay_root"
      if [ "''${CLAUDE_HIERARCHICAL_SKILLS_PRINT:-}" = "1" ]; then
        printf 'real=%s\n' "$REAL_CLAUDE"
        printf 'overlay=\n'
        printf 'skills=0\n'
        printf 'argv:'
        printf ' %q' "$REAL_CLAUDE" "$@"
        printf '\n'
        exit 0
      fi
      exec "$REAL_CLAUDE" "$@"
    fi

    if [ "''${CLAUDE_HIERARCHICAL_SKILLS_DEBUG:-}" = "1" ]; then
      printf 'claude wrapper: inherited skill overlay: %s\n' "$overlay_root" >&2
      printf 'claude wrapper: ancestor skill dirs:\n' >&2
      printf '  %s\n' "''${ancestor_skill_dirs[@]}" >&2
    fi

    if [ "''${CLAUDE_HIERARCHICAL_SKILLS_PRINT:-}" = "1" ]; then
      printf 'real=%s\n' "$REAL_CLAUDE"
      printf 'overlay=%s\n' "$overlay_root"
      printf 'skills=%s\n' "$selected_count"
      find "$overlay_skills" -mindepth 1 -maxdepth 1 \( -type d -o -type l \) -print | sort
      printf 'argv:'
      printf ' %q' "$REAL_CLAUDE" --plugin-dir "$overlay_root" "$@"
      printf '\n'
      exit 0
    fi

    exec "$REAL_CLAUDE" --plugin-dir "$overlay_root" "$@"
  '';
  claudeWrapper = pkgs.writeShellApplication {
    name = "claude";
    runtimeInputs = with pkgs; [
      coreutils
      findutils
    ];
    text = claudeWrapperScript;
  };

  # --- Live session tracker (drives the Claude Pets screensaver) ---
  # On each lifecycle hook, upsert ~/.cache/claude-sessions/<session_id>.json so
  # the screensaver can show which sessions are waiting on you. Producers are
  # these hooks; the consumer (configs/screensaver) just reads the directory.
  # State contract:
  #   attention  Stop / idle_prompt — finished, your move
  #   asking     PreToolUse(AskUserQuestion) — blocked on a question (urgent)
  #   working    UserPromptSubmit / PostToolUse;   idle  SessionStart
  # Stop + Notification(idle_prompt) and the AskUserQuestion hooks all fire under
  # bypassPermissions. Captures $TMUX_PANE from the env to locate the pane.
  # Always exits 0 so a hook can never wedge a session.
  claudeSessionTracker = pkgs.writeShellApplication {
    name = "claude-session-tracker";
    runtimeInputs = with pkgs; [ coreutils findutils jq ];
    text = ''
      INPUT="$(cat)"

      SID="$(jq -r '.session_id // empty' <<<"$INPUT" 2>/dev/null || true)"
      [ -n "$SID" ] || exit 0

      EVENT="$(jq -r '.hook_event_name // empty' <<<"$INPUT" 2>/dev/null || true)"
      CWD="$(jq -r '.cwd // empty' <<<"$INPUT" 2>/dev/null || true)"

      DIR="$HOME/.cache/claude-sessions"
      mkdir -p "$DIR" 2>/dev/null || true
      F="$DIR/$SID.json"

      # Best-effort prune of stale files (>24h) in case SessionEnd never fired.
      find "$DIR" -maxdepth 1 -type f -name '*.json' -mmin +1440 -delete 2>/dev/null || true

      case "$EVENT" in
        SessionEnd)
          rm -f "$F"
          exit 0
          ;;
        PreToolUse)
          # Only the interactive AskUserQuestion tool is wired to this event, so
          # reaching here means Claude is blocked asking the user something.
          STATE="asking"
          ;;
        UserPromptSubmit | PostToolUse)
          STATE="working"
          ;;
        Stop | Notification)
          STATE="attention"
          ;;
        *)
          STATE="idle"
          ;;
      esac

      NOW="$(date +%s 2>/dev/null || echo 0)"

      if jq -n \
        --arg sid "$SID" \
        --arg cwd "$CWD" \
        --arg state "$STATE" \
        --arg event "$EVENT" \
        --arg pane "''${TMUX_PANE:-}" \
        --argjson now "$NOW" \
        '{session_id: $sid, cwd: $cwd, state: $state, event: $event, tmux_pane: $pane, updated_at: $now}' \
        >"$F.tmp" 2>/dev/null; then
        mv -f "$F.tmp" "$F" 2>/dev/null || true
      else
        rm -f "$F.tmp" 2>/dev/null || true
      fi

      exit 0
    '';
  };
  sessionTrackerCmd = "${claudeSessionTracker}/bin/claude-session-tracker";
  # Every lifecycle event runs the same tracker command.
  trackerHook = [{ type = "command"; command = sessionTrackerCmd; }];

  # --- Account-email guard (every host) ---
  # Claude Code (2.1.317+) has a built-in privacy check, cc-plugin-privacy,
  # that stops any shell or web call whose input holds the signed-in account's
  # email address and waits for a person to approve it, in every permission
  # mode, bypass included. An agent working unattended then sits on that card
  # until someone taps it. This hook denies exactly those calls first, at once,
  # with an instruction (carry on with a placeholder such as test@example.com),
  # so the agent keeps going. When the person really asked for their address,
  # the agent repeats the call and gets the built-in card: one tap.
  #
  # It mirrors the built-in check, reads the address at run time (none is
  # stored here), costs an ordinary call ~15 ms of bash, and fails open: any
  # problem lets the call through to the built-in check. Sub-agents get no
  # repeat. Tests and a mutation check: account-email-guard/.
  accountEmailGuard = pkgs.writeShellScript "claude-account-email-guard" ''
    PATH=${lib.makeBinPath [ pkgs.coreutils pkgs.gnugrep ]}''${PATH:+:$PATH}
    CLAUDE_EMAIL_GUARD_PYTHON=''${CLAUDE_EMAIL_GUARD_PYTHON:-${pkgs.python3}/bin/python3}
    CLAUDE_EMAIL_GUARD_PY=''${CLAUDE_EMAIL_GUARD_PY:-${./account-email-guard/claude_account_email_guard.py}}
    ${builtins.readFile ./account-email-guard/claude-account-email-guard}
  '';
  accountEmailGuardHook = {
    # The tools the built-in check covers, plus the file tools, so a denied
    # agent can't just move the address into a script.
    matcher = "^(Bash|Monitor|PowerShell|Tmux|WebFetch|WebSearch|WebBrowser|Write|Edit|MultiEdit|NotebookEdit)$";
    hooks = [{ type = "command"; command = "${accountEmailGuard}"; timeout = 10; }];
  };

  # --- Permission mode: one decision, two vocabularies ---
  # Claude runs two ways on festie, and each reads a DIFFERENT file under a
  # DIFFERENT key name for the same concept:
  #
  #   bare `claude` (Tailscale SSH, cron)  ~/.claude/settings.json   permissions.defaultMode
  #   every Codeman session (the web UI)   ~/.codeman/settings.json  claudeMode
  #
  # Codeman turns its key into an explicit CLI flag at spawn, and a command-line
  # argument outranks a user settings file — so for anything launched from the web
  # UI, which on festie is everything, Codeman's key WINS and the key below is
  # dead weight. Setting only one of them is precisely how this drifted: #92 moved
  # this file to "auto" for good reasons, Codeman's own dropdown was later set to
  # "auto" by hand, and nothing in any repo recorded either half of that.
  #
  # So it is derived, not restated. configs/codeman owns the decision (it is that
  # tool's config, in that tool's vocabulary); this table only translates the
  # spelling. Hosts without Codeman — trueswiftie, ninezeroes — are NOT disposable
  # containers and keep the classifier-guarded mode regardless.
  codemanToClaudeMode = {
    "dangerously-skip-permissions" = "bypassPermissions";
    "auto" = "auto";
    # Codeman passes no flag for either of these, so Claude Code falls through to
    # this file; "default" (Manual) is the honest equivalent. allowedTools adds an
    # --allowedTools list on top, which has no defaultMode spelling at all.
    "normal" = "default";
    "allowedTools" = "default";
  };
  codemanPermissionMode = config.programs.codeman.claudePermissionMode;

  # A host where every session is launched by Codeman (festie). Several things
  # that work from an interactive shell do not work there, and each still cost
  # time on every call -- see where this is used below.
  codemanHost = config.programs.codeman.enable;
  permissionDefaultMode =
    if config.programs.codeman.enable && codemanPermissionMode != null
    then codemanToClaudeMode.${codemanPermissionMode}
    else "auto";

  # Claude Code settings as a Nix attrset for better maintainability
  claudeSettings = {
    autoUpdaterStatus = "disabled";
    cleanupPeriodDays = 99999;
    alwaysThinkingEnabled = true;

    # Pinned to the classic main-screen renderer ("default"; the other value is
    # "fullscreen"). Unset, Claude Code picks per machine: in 2.1.283, fullscreen
    # on what it treats as a fresh install, otherwise whatever two server-side
    # feature flags say, so a host can switch renderer with nothing changing
    # here. Fullscreen made scrolling noticeably slow on festie, which is why
    # #104's `tui = "fullscreen"` was reverted (73d3a5d); the revert left the
    # choice to that same per-machine logic.
    #
    # Set here rather than with `/tui default` for the reason #104 gave: that
    # command saves into ~/.claude/settings.json, which on festie is a read-only
    # symlink into the Nix store. CLAUDE_CODE_NO_FLICKER=1 still wins over this
    # key, so that is how to try fullscreen for a single session.
    tui = "default";

    # Trust only the explicitly-listed project MCP servers rather than
    # auto-approving whatever a given <repo>/.mcp.json declares. The allowlist is
    # derived from the same inventory that writes the servers
    # (writeProjectLocalMcpServers), so the two can never drift; the declared
    # project servers still load, and anything undeclared does not auto-run.
    # (Supersedes the old stale enabledMcpjsonServers=["grafana"].)
    enableAllProjectMcpServers = false;
    enabledMcpjsonServers = lib.unique
      (lib.concatMap (p: builtins.attrNames p.mcpServers) mcpInventory.projectLocal);

    # Derived from configs/codeman — see the table above for why this is not a
    # literal, and why it governs only a BARE `claude` (Tailscale SSH, cron, a
    # shell in the pod) rather than the sessions you actually work in.
    #
    # Derived rather than left to `/auto-mode-setup` for the original reason too:
    # that wizard saves its result into ~/.claude/settings.json, and on festie
    # that path is a read-only symlink into the Nix store. The scan ran, drafted
    # a proposal, failed to write, and re-offered itself on the next session —
    # every deploy, forever. Configuration that a tool cannot persist has to come
    # from here.
    permissions.defaultMode = permissionDefaultMode;

    # Suppress the one-time "bypass permissions mode, do you accept?" startup
    # prompt, which would otherwise block an unattended session on a fresh
    # volume. NOTE: not in the documented settings.json reference, so it may be
    # a no-op on current Claude Code; the documented path is the
    # --dangerously-skip-permissions CLI flag, which is exactly what Codeman
    # passes. Load-bearing only for the bare-`claude` case, and only on a host
    # where the mode above resolves to bypassPermissions.
    skipDangerousModePermissionPrompt = true;

    # Read only while the mode above resolves to `auto`, and kept regardless: it
    # is the expensive-to-rebuild half of this file, and leaving it in place makes
    # going back to the classifier a one-word change in hosts/festie rather than
    # an archaeology exercise. Inert, not stale.
    #
    # Only `environment` is set. allow / soft_deny / hard_deny fall back to the
    # shipped defaults per-key (17 / 66 / 1 rules — see `claude auto-mode
    # defaults`), and those are a better-maintained baseline than anything
    # hand-written here. This section is the half the wizard personalises: it is
    # spliced into the classifier prompt, so every entry should be a checkable
    # fact rather than an aspiration. Same `**Key**: value` shape as the
    # defaults, and it replaces the whole default list rather than merging, so
    # slots that are genuinely unset still have to say so.
    autoMode.environment = [
      "**Organization**: Lyric (lyric.tech) for work; personal projects otherwise"
      "**Primary use of Claude Code**: software development, plus operating a single-node k3s homelab"
      "**Cloud provider(s)**: AWS, GCP and Azure — all three CLIs are installed, and `mic switch` shells out to them for cluster credentials"
      "**Repository visibility**: rounakdatta/dotfiles, rounakdatta/agentfest and rounakdatta/homelab.setup are public; rounakdatta/agent-smith and lyric-tech/* are private"
      "**Internal sharing / snippet hosting**: snibox on the homelab — treat public paste/gist services as outside the trust boundary"
      "**Org-specific CLIs**: `mic` (lyric-tech/mic), for Lyric cluster access and deploys"
      "**Secrets management**: pass/gopass backed by a GPG key for local secrets; Bitwarden as the source of truth for cluster Secrets, synced by ansible"
      "**CI/CD deploy targets**: GitHub Actions, which joins the tailnet and reaches the k3s cluster over Tailscale SSH"
      "**Network posture**: administration is tailnet-only, but the Traefik ingress on taptappers.club is reachable from the public internet"
      "**Protected deployment namespaces / environments**: apps, databases, velero, tinyauth and kube-system on the k3s cluster"
      "**Data retention / declassification**: None configured"
      "**Trusted repo**: The git repository the agent started in (its working directory) and its configured remote(s)"
      "**Source control**: github.com/rounakdatta/*, github.com/lyric-tech/*, and gitlab.com/rounakdatta/pass"
      "**Trusted internal domains**: *.taptappers.club and *.lyric.tech"
      "**Trusted cloud buckets**: the Cloudflare R2 bucket holding Velero backups"
      "**Key internal services**: notprod-grafana.lyric.tech, prod-grafana.lyric.tech, prototype.lyric.tech, and the homelab services on *.taptappers.club"
      "**Internal package registry**: ghcr.io/rounakdatta (container images and Helm charts)"
      "**Sensitive data locations & audiences**: ~/.password-store, ~/.ssh, ~/.gnupg, ~/.secrets, ~/.gitconfig.https and /run/secrets/agentfest — plus any file or store holding personal data, confidential business data, credentials, or regulated data"
      "**Sensitive remote targets**: any namespace, host or container whose name carries `prod` or `production` as a whole word or name segment"
      "**Protected IaC scopes**: IAM, RBAC, networking, quota and node-pool resources; anything whose name or tag carries `prod` or `production` as a whole word or name segment"
    ];

    env = {
      CLAUDE_CODE_EFFORT_LEVEL = "max";
    };
    # Empty event lists are dropped, so a host where none of these apply writes
    # no hooks at all rather than a set of empty ones.
    hooks = lib.filterAttrs (_: groups: groups != [ ]) {
      # Live session tracking (see claudeSessionTracker above). Every event
      # upserts the per-session state file the screensaver (configs/screensaver)
      # reads -- its ONLY consumer, and a macOS one. Anywhere else nothing reads
      # ~/.cache/claude-sessions, and each run (~90 ms) sat on every prompt, turn
      # end and notification for nothing, so these are darwin-only.
      #
      # PreToolUse on AskUserQuestion => "asking": Claude is blocked on a question,
      # the most urgent "needs you" signal. PostToolUse clears it back to
      # "working" once you've answered.
      # (Hooks for the built-in AskUserQuestion tool are undocumented but confirmed
      # to fire — verified live via ~/.cache/claude-sessions.)
      PreToolUse = [ accountEmailGuardHook ]
        ++ lib.optionals isDarwin [{ matcher = "AskUserQuestion"; hooks = trackerHook; }];
      UserPromptSubmit = lib.optionals isDarwin [{ hooks = trackerHook; }];
      Stop = lib.optionals isDarwin [{ hooks = trackerHook; }];
      Notification = lib.optionals isDarwin [{ matcher = "idle_prompt"; hooks = trackerHook; }];
      SessionStart = lib.optionals isDarwin [{ hooks = trackerHook; }];
      SessionEnd = lib.optionals isDarwin [{ hooks = trackerHook; }];

      PostToolUse =
        lib.optionals config.programs.offload.enable [{
          matcher = "Bash";
          hooks = [{ type = "command"; command = "${config.programs.offload.hint}"; timeout = 5; }];
        }]
        ++ lib.optionals isDarwin [{ matcher = "AskUserQuestion"; hooks = trackerHook; }]
        # bash-history: writes each Bash tool call into atuin. atuin refuses
        # without $ATUIN_SESSION, which only its shell integration sets -- and a
        # session Codeman launches never has it. On festie this failed on every
        # single Bash call (atuin held 0 entries, ever) while costing ~200 ms a
        # call, so it is left to hosts where Claude runs from a shell.
        ++ lib.optionals (!codemanHost) [{
          matcher = "Bash";
          hooks = [
            {
              type = "command";
              command = "bunx github:nitsanavni/bash-history-mcp#5243b0156580bbac7395066f5c79bfd54d16e654 hook";
            }
          ];
        }];
    };
  }
  # A personal statusLine everywhere except under Codeman. Codeman wraps every
  # session's statusline in its own exporter (~/.codeman/statusline-exporter.sh):
  # with no user command it prints Codeman's stock line -- model, input/output
  # tokens, context used -- from one localhost call. With this one set, festie
  # ran `npx ccusage@latest` on every render instead: a full npm exec, a registry
  # lookup, then a re-parse of every session log, in bursts of 5-6 overlapping
  # ~3.7 s runs -- about 0.4 of a core, continuously, on the node every other
  # workload shares.
  // lib.optionalAttrs (!codemanHost) {
    statusLine = {
      type = "command";
      command = "bash -c 'basename $(dirname $(pwd))/$(basename $(pwd)); git branch --show-current 2>/dev/null | xargs -I{} echo \" ({})\" || true; echo -n \" | \"; npx ccusage@latest statusline' | tr -d '\\n'";
    };
  };

  # Claude Code plugin marketplaces (GitHub repos)
  claudePluginMarketplaces = [
    "thedotmack/claude-mem"
  ];

  # Plugins to install (plugin-name or plugin-name@marketplace-name)
  claudePlugins = [
    "claude-mem"
  ];

  # Remote MCP servers connect over Claude Code's own HTTP transport
  # (`type = "http"`), not through an `npx mcp-remote` stdio bridge. From
  # Claude Code 2.1.283 the client opens with a `server/discover` probe before
  # `initialize`. zepp-life's server (Python MCP SDK) rejects the probe with a
  # 400 but still sets an mcp-session-id header on that error. Whenever that
  # reply comes back before `initialize` has left the bridge, mcp-remote adopts
  # the id, sends `initialize` with it, gets a 404 "Session not found", and only
  # logs it, so Claude Code gives up at the 30s connect timeout. Being a race,
  # it fails only some sessions. The native transport does not have this
  # problem, and there is no npm download on session start.
  #
  # headersHelper for the servers that take a bearer token: prints
  # {"Authorization":"Bearer <line 1 of a pass entry>"}. Claude Code runs it on
  # every connect (session start and reconnect), so no token is ever written to
  # ~/.claude.json or a .mcp.json.
  #
  # It exits non-zero rather than print an empty bearer. An inline
  # `$(pass show ...)` would send `Bearer ` whenever the entry is missing or the
  # agent can't decrypt; the server answers 401 and pass's error is lost (#109
  # chased that same empty `Bearer ` from another cause). This way the MCP log
  # says the headersHelper failed, and running it by hand prints pass's error.
  #
  # A store path plus one argument also keeps quotes out of the command, which
  # matters: both activation scripts below splice the server JSON between
  # single quotes.
  mcpPassBearer = pkgs.writeShellApplication {
    name = "mcp-pass-bearer";
    runtimeInputs = with pkgs; [ gnused jq ];
    text = ''
      # Line 1 only: pass's convention for the secret, and ink-lyric keeps
      # metadata on the lines after it. sed rather than head, which can close
      # the pipe while pass is still writing and so trip pipefail.
      token="$(pass show "$1" | sed -n 1p)"
      if [ -z "$token" ]; then
        echo "mcp-pass-bearer: the first line of $1 is empty" >&2
        exit 1
      fi
      jq -cn --arg token "$token" '{Authorization: "Bearer \($token)"}'
    '';
  };
  bearerFromPass = entry: "${mcpPassBearer}/bin/mcp-pass-bearer ${entry}";

  # Grafana's MCP server reads its URL and token from the environment. The
  # launchers used to set both as bare `VAR=…` lines inside `bash -c`, which
  # never exports them: mcp-grafana saw neither and fell back to
  # http://localhost:3000, so both servers were dead from 11-14 on while looking
  # configured. This exports them, takes pass's line 1 only (the entries carry
  # notes after the token), and refuses to start on an empty token rather than
  # connect anonymously. The tokens rotate monthly (helm-charts-v2
  # admin-ops-grafana.yml mails new ones on the 1st), see configs/aha.
  grafanaMcp = pkgs.writeShellApplication {
    name = "grafana-mcp";
    runtimeInputs = with pkgs; [ gnused uv ];
    text = ''
      token="$(pass show "$2" | sed -n 1p)"
      if [ -z "$token" ]; then
        echo "grafana-mcp: the first line of $2 is empty (or pass is locked)" >&2
        exit 1
      fi
      export GRAFANA_URL="$1" GRAFANA_SERVICE_ACCOUNT_TOKEN="$token"
      exec uvx mcp-grafana@1.6.1 -t stdio -debug
    '';
  };

  # Where npx keeps an MCP server's program, for a shell to run it. Run by npx
  # itself, each chat's server has the whole npm beside it, waiting: 80 MB.
  npxPath = package: program:
    ''"$(npx -y --prefer-offline --package=${package} -c 'command -v ${program}')"'';

  # Single MCP inventory for clarity:
  # - `global` -> merged into ~/.claude.json (user-level)
  # - `projectLocal` -> written into <path>/.mcp.json (directory-level)
  mcpInventory = {
    global =
      # The reader half of bash-history (its hook is above): nothing to read
      # where the hook cannot write, and on festie it never connected anyway.
      lib.optionalAttrs (!codemanHost)
        {
          bash-history = {
            command = "bunx";
            args = [
              "github:nitsanavni/bash-history-mcp#5243b0156580bbac7395066f5c79bfd54d16e654"
              "mcp"
            ];
          };
        }
      # (not on a computer that borrows: home lends no key to Rounak's phone)
      // lib.optionalAttrs (!config.programs.borrow.enable) {
        # playwright = {
        #   command = "npx";
        #   args = [
        #     "@playwright/mcp@latest"
        #     "--extension"
        #   ];
        #   env = {
        #     # I think this is ok to be pubic, it's local to my browser anyway
        #     PLAYWRIGHT_MCP_EXTENSION_TOKEN = "7-yFGyEzSGhYDUCvdQXnZ0fzgEr0g2HuTyMhuWKgiLI";
        #   };
        # };
        # The Android device MCP (roundroid). Moved off the bare tailnet name
        # `http://roundroid:8080` onto a public HTTPS host, because the tailnet
        # name resolves nowhere on festie -- it has no tailscale and no tailnet
        # interface, so this server timed out on every single session there.
        # The new host is TLS behind Cloudflare.
        #
        # Bearer token from pass (bearerFromPass above):
        #   pass insert api-keys/android-mcp
        android-remote-control = {
          type = "http";
          url = "https://roundroid.taptappers.club/mcp";
          headersHelper = bearerFromPass "api-keys/android-mcp";
        };
      };

    projectLocal = [
      # Sample project-local MCP profile for ~/personal
      {
        path = "${homeDir}/personal";
        mcpServers = {
          # No auth on connect: each session signs in to Zerodha through the
          # server's own `login` tool.
          kite = {
            type = "http";
            url = "https://mcp.kite.trade/mcp";
          };
          # OAuth, run by Claude Code itself: sign in once from /mcp, or with
          # `claude mcp login zomato` from ~/personal. Claude Code keeps and
          # refreshes the token; none of it lands in .mcp.json.
          zomato = {
            type = "http";
            url = "https://mcp-server.zomato.com/mcp";
          };
          # Zepto's own server, signed in to the same way (`claude mcp login
          # zepto`, a phone number and a one-time code). Orders are real.
          # The server suggests tools:read alone, and Claude Code asks for no
          # more by itself; tools:write is for the cart and orders.
          zepto = {
            type = "http";
            url = "https://mcp.zepto.co.in/mcp";
            oauth.scopes = "tools:read tools:write";
          };
          strava = {
            command = "bash";
            args = [
              "-c"
              ''
                exec env \
                  STRAVA_CLIENT_ID="$(pass show api-keys/strava-client-id)" \
                  STRAVA_CLIENT_SECRET="$(pass show api-keys/strava-client-secret)" \
                  STRAVA_ACCESS_TOKEN="$(pass show api-keys/strava-access-token)" \
                  STRAVA_REFRESH_TOKEN="$(pass show api-keys/strava-refresh-token)" \
                  ${npxPath "@r-huijts/strava-mcp-server@1.5.0" "strava-mcp-server"}
              ''
            ];
          };
          hevy = {
            command = "bash";
            args = [
              "-c"
              ''
                exec env HEVY_API_KEY="$(pass show api-keys/hevy)" \
                  ${npxPath "hevy-mcp@6.2.7" "hevy-mcp"}
              ''
            ];
          };
          # zepp-life (https://zepp.taptappers.club/mcp): Mi Band data served
          # from a local archive in the homelab, not from Zepp's cloud. The
          # server that first broke under mcp-remote (see bearerFromPass
          # above). Bearer token:
          #   pass insert api-keys/zepp-life/mcp-bearer
          #
          # Two DIFFERENT credentials are involved and confusing them is the
          # easy mistake. This one authenticates *you to the endpoint*. The
          # other, api-keys/zepp-life/apptoken, is the Zepp session cookie the
          # cluster's nightly CronJob uses to fetch FROM Zepp -- it is a browser
          # cookie and it expires. Both are mirrored in Bitwarden
          # (zepp-life-mcp/bearer_token, zepp-life-mcp/apptoken), which is what
          # the cluster Secret syncs from.
          #
          # The server runs read-only: it exposes queries and no sync_data, and
          # every answer comes from local SQLite without touching the network.
          # So a lapsed apptoken breaks the nightly sync and nothing here --
          # queries keep working against whatever is already archived.
          zepp-life = {
            type = "http";
            url = "https://zepp.taptappers.club/mcp";
            headersHelper = bearerFromPass "api-keys/zepp-life/mcp-bearer";
          };
        };
      }
      {
        path = "${homeDir}/work";
        mcpServers = lyricWorkMcpServers;
      }
      {
        # byoc is a Codeman case in its own right, so sessions start with it as
        # the working directory — and project MCP resolves from <cwd>/.mcp.json
        # with no walk upwards. Skills do climb (Claude Code reads each ancestor
        # that has a CLAUDE.md, and both levels here do), which makes the
        # asymmetry easy to miss: a session started in byoc would see all of its
        # skills and none of Lyric's servers, `notprod-lyric-deploy` — the one
        # those skills lean on — included.
        #
        # Same servers as the parent rather than a subset: byoc work is Lyric
        # work, and a second list would drift the moment either is edited.
        path = "${homeDir}/work/byoc";
        mcpServers = lyricWorkMcpServers;
      }
    ];
  };

  # Shared by ~/work and ~/work/byoc, see the note above.
  lyricWorkMcpServers = {
    notprod-grafana-lyric = {
      command = "${grafanaMcp}/bin/grafana-mcp";
      args = [ "https://notprod-grafana.lyric.tech" "api-keys/notprod-grafana-lyric" ];
    };
    prod-grafana-lyric = {
      command = "${grafanaMcp}/bin/grafana-mcp";
      args = [ "https://prod-grafana.lyric.tech" "api-keys/prod-grafana-lyric" ];
    };
    notprod-lyric-deploy = {
      command = "mic";
      args = [
        "mcp"
      ];
    };
    # Lyric Prototype platform (https://prototype.lyric.tech/mcp). The scoped
    # bearer key comes from pass (bearerFromPass above). Mint it under
    # Prototype > Developer Tools, then create the pass entry:
    #   pass insert api-keys/lyric-prototype
    lyric-prototype = {
      type = "http";
      url = "https://prototype.lyric.tech/mcp";
      headersHelper = bearerFromPass "api-keys/lyric-prototype";
    };
    # Ink (https://get.ink/mcp): an agent-facing infinite canvas.
    #
    # An Ink token is scoped to ONE board and grants write access to that board
    # and nothing else, so header auth means one server entry per board — hence
    # the -lyric suffix, leaving ink-personal free for a global entry later.
    # Secrets live under a getink/ namespace keyed by board:
    #   pass insert --multiline api-keys/getink/lyric
    #   <token on line 1>
    #   board: brd_9r5fvcbqbdt2r8x7wgjc
    #   url:   https://get.ink/b/brd_9r5fvcbqbdt2r8x7wgjc
    #   title: Lyric
    #
    # The board id is NOT a secret, but it still has to reach a fresh session,
    # and the work/ CLAUDE.md files are not managed here — so it rides along as
    # line 2 of the same entry. That is safe only because bearerFromPass sends
    # line 1 alone: `pass show` prints the whole file, and the trailing
    # metadata would otherwise land in the auth header.
    #
    # Two things the API will not tell you: a token is displayed only once, at
    # board creation, and an unclaimed board is deleted after 30 days. Both are
    # prerequisites for this entry doing anything, not footnotes.
    #
    # The REST API is CORS-open bearer auth and needs no local state, so this
    # entry is ergonomics — `curl` with the same pass lookup works without it.
    ink-lyric = {
      type = "http";
      url = "https://get.ink/mcp";
      headersHelper = bearerFromPass "api-keys/getink/lyric";
    };
    # Lyric Support Tracker: every eng_support* Slack thread as a ticket. Read-only.
    # The key is shown once, at https://tracker.lyric.tech/settings:
    #   pass insert api-keys/lyric/support-tracker
    support-tracker-lyric = {
      type = "http";
      url = "https://tracker.lyric.tech/supportservice/mcp";
      headersHelper = bearerFromPass "api-keys/lyric/support-tracker";
    };
  };
in
{
  # Only the wrapper goes on PATH as `claude`; the real binary is referenced by
  # absolute store path from inside it, which keeps it in the closure without
  # two derivations fighting over bin/claude.
  home.packages = [
    claudeWrapper
  ]
  # bun, for the two things above that shell out to `bunx`: the PostToolUse
  # Bash hook and the bash-history MCP server. trueswiftie gets bun from
  # Homebrew ("oven-sh/bun/bun" in hosts/trueswiftie/software.nix), so it must
  # not also get a Nix copy fighting for bin/bun — same darwin/Linux split as
  # defaultClaudeBinary above, for the same reason.
  #
  # Without this on a Linux host, EVERY Bash tool call ends in
  #
  #   PostToolUse:Bash hook error
  #   Failed with non-blocking status code: /bin/sh: line 1:
  #   bunx: command not found
  #
  # and the bash-history server never starts at all. Non-blocking, so it only
  # ever looked like noise — but it fired on every single command.
  ++ lib.optional (!isDarwin) pkgs.bun;

  # Create ~/.claude directory and settings.json
  home.file.".claude/settings.json" = {
    text = builtins.toJSON claudeSettings;
  };

  # The guard's other half (see accountEmailGuard): the instruction that keeps
  # agents from putting the address into calls in the first place. Its own file
  # in ~/.claude/rules, which Claude Code loads into every session, so no host's
  # own ~/.claude/CLAUDE.md is touched.
  home.file.".claude/rules/account-email.md".source = ./account-email-guard/account-email.md;

  # Ensure the .claude directory has correct permissions
  home.activation.createClaudeDirectory = lib.hm.dag.entryBefore [ "writeBoundary" ] ''
    mkdir -p ${config.home.homeDirectory}/.claude
    chmod 700 ${config.home.homeDirectory}/.claude
  '';

  # Install Claude Code plugins declaratively
  home.activation.installClaudePlugins = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
    CLAUDE="${defaultClaudeBinary}"
    if [ -x "$CLAUDE" ]; then
      ${lib.concatMapStringsSep "\n      " (m: ''
        $CLAUDE plugin marketplace add ${m} 2>/dev/null || true
      '') claudePluginMarketplaces}

      ${lib.concatMapStringsSep "\n      " (p: ''
        $CLAUDE plugin install ${p} --scope user 2>/dev/null || true
      '') claudePlugins}
    fi
  '';

  # The same inventory as data, for the agents that are not Claude Code
  # (configs/agents): Codex, OpenCode and Antigravity get these servers from it.
  # It holds no secrets, only the pass entries' names inside each helper.
  xdg.configFile."agent-mcp/inventory.json".text = builtins.toJSON mcpInventory;

  # Merge global MCP servers into ~/.claude.json, preserving all other state.
  # escapeShellArg, because a server's command can hold quotes of its own
  # (npxPath's does): jq then refused the value, and the old servers stayed.
  home.activation.mergeGlobalMcpServers = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
    CLAUDE_JSON="${config.home.homeDirectory}/.claude.json"

    if [ -f "$CLAUDE_JSON" ]; then
      ${pkgs.jq}/bin/jq --argjson newServers ${lib.escapeShellArg (builtins.toJSON mcpInventory.global)} \
        '.mcpServers = $newServers' \
        "$CLAUDE_JSON" > "$CLAUDE_JSON.tmp" && mv "$CLAUDE_JSON.tmp" "$CLAUDE_JSON"
    else
      echo ${lib.escapeShellArg (builtins.toJSON { mcpServers = mcpInventory.global; })} | ${pkgs.jq}/bin/jq '.' > "$CLAUDE_JSON"
    fi
  '';

  # Write project-local MCP servers into each configured <path>/.mcp.json
  home.activation.writeProjectLocalMcpServers = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
    JQ_BIN="${pkgs.jq}/bin/jq"
    ${lib.concatMapStringsSep "\n\n    " (profile: ''
      PROJECT_DIR="${profile.path}"
      PROJECT_MCP_JSON="$PROJECT_DIR/.mcp.json"

      # Create the directory rather than skipping it. These paths are not
      # incidental — they are where this module declares the profiles to live,
      # so "missing" means the profile is dead, not that the host opted out. A
      # fresh festie volume has neither ~/personal nor ~/work, and the old
      # branch no-opped with a single line that read like a deliberate choice
      # while every server in the profile silently never loaded.
      #
      # Idempotent, and a no-op on a host where the path is already a checkout.
      mkdir -p "$PROJECT_DIR"

      if [ -f "$PROJECT_MCP_JSON" ]; then
        "$JQ_BIN" --argjson newServers ${lib.escapeShellArg (builtins.toJSON profile.mcpServers)} \
          '.mcpServers = $newServers' \
          "$PROJECT_MCP_JSON" > "$PROJECT_MCP_JSON.tmp" && mv "$PROJECT_MCP_JSON.tmp" "$PROJECT_MCP_JSON"
      else
        echo ${lib.escapeShellArg (builtins.toJSON { inherit (profile) mcpServers; })} | "$JQ_BIN" '.' > "$PROJECT_MCP_JSON"
      fi
    '') mcpInventory.projectLocal}
  '';
}
