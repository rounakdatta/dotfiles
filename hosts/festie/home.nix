{ config, pkgs, user, ... }:

let
  # Beads (`bd`) for programs.paseo.beads below, at 1.3.3 or newer: earlier
  # releases let a cloned repo's committed `.beads/.env` or remote URL run a
  # command, and the nixpkgs pinned here has 1.3.2. This is the upstream
  # release binary, which is linked against /lib64/ld-linux-x86-64.so.2, so it
  # is patched to Nix's glibc rather than trusting the image to carry that path.
  beads = pkgs.stdenv.mkDerivation rec {
    pname = "beads";
    version = "1.3.4";
    src = pkgs.fetchurl {
      url = "https://github.com/gastownhall/beads/releases/download/v${version}/beads_${version}_linux_amd64.tar.gz";
      hash = "sha256-F1wmkEveP/kWjSKC/2tW8XsX9gwi+lrLPazJ+zRlMDo=";
    };
    sourceRoot = ".";
    nativeBuildInputs = [ pkgs.autoPatchelfHook ];
    installPhase = ''
      runHook preInstall
      install -Dm755 bd $out/bin/bd
      runHook postInstall
    '';
  };

  # Antigravity's CLI (`agy`), for Paseo's built-in Antigravity provider, which
  # needs 1.1.15 or newer. nixpkgs at this pin has 1.4.8; this is the same
  # Google release binary at 1.5.2. `agy` updates itself in the background, but
  # it cannot write to the store, so the version here is the one that runs.
  antigravity-cli = pkgs.antigravity-cli.overrideAttrs {
    version = "1.5.2";
    src = pkgs.fetchurl {
      url = "https://storage.googleapis.com/antigravity-public/antigravity-cli/1.5.2-6638575329083392/linux-x64/cli_linux_x64.tar.gz";
      hash = "sha512-M3ELzotyAXy6KQYN6IX0nFpaGI0TF0olHNmACyVFSLE8hbuyUXV9/rFoO3gcjcIsd5E4jdk5PxA889ItSHu3OA==";
    };
  };

  # Google Chrome with fonts it can find. The image ships no /etc/fonts and
  # nixpkgs' fontconfig looks nowhere else, so Chrome fell back to one font and
  # crashed outright on some pages (Gmail, blog.boidu.dev: "FATAL:
  # SkFontMgr_FontConfigInterface.cpp: Not implemented"). A hand-made
  # ~/.config/chrome-fontconfig fixed it until nix GC, then until the next pod
  # restart. Here the fonts and their fonts.conf are part of this profile's
  # closure, so they are baked into the image. Every launcher (agent-browser,
  # Playwright's executablePath, scripts) execs one of these two names, so
  # wrapping them covers all of them. Chrome itself is reused as is: it is
  # unfree, so rebuilding it would mean no binary cache. --set-default leaves a
  # FONTCONFIG_FILE exported by hand in charge.
  # fontconfig's own conf.d carries the sans/serif/monospace/emoji aliases.
  chromeFonts = pkgs.writeText "chrome-fonts.conf" ''
    <?xml version="1.0"?>
    <!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">
    <fontconfig>
      <include>${pkgs.fontconfig.out}/etc/fonts/conf.d</include>
      <dir>${pkgs.dejavu_fonts}/share/fonts</dir>
      <dir>${pkgs.noto-fonts-color-emoji}/share/fonts</dir>
      <cachedir prefix="xdg">fontconfig</cachedir>
    </fontconfig>
  '';
  google-chrome = pkgs.symlinkJoin {
    name = "google-chrome-with-fonts";
    paths = [ pkgs.google-chrome ];
    nativeBuildInputs = [ pkgs.makeWrapper ];
    postBuild = ''
      for bin in google-chrome google-chrome-stable; do
        wrapProgram "$out/bin/$bin" --set-default FONTCONFIG_FILE ${chromeFonts}
      done
    '';
  };

  # OpenCode 2, for Paseo's OpenCode provider (2.0.10 or newer). nixpkgs at
  # this pin cannot build it (its `bun install` no longer matches the pinned
  # hash, which is also why the binary cache lacks it), so this is upstream's
  # release binary. It is a Bun single-file executable: patching its ELF would
  # cut off the program appended to it, so it is left as built and runs
  # through the image's FHS loader, like Claude Code's native binary.
  opencode = pkgs.stdenvNoCC.mkDerivation rec {
    pname = "opencode";
    version = "2.2.6";
    src = pkgs.fetchurl {
      url = "https://github.com/anomalyco/opencode/releases/download/v${version}/opencode-linux-x64.tar.gz";
      hash = "sha256-CLsh1jJs50DZHM5+voimU2kz9uHjA1O5GgawHyXaMGw=";
    };
    sourceRoot = ".";
    dontFixup = true;
    installPhase = ''
      runHook preInstall
      install -Dm755 opencode $out/bin/opencode
      runHook postInstall
    '';
  };
in
{

  imports = [
    ../../configs
  ];

  home = {
    stateVersion = "23.05";
    username = user.username;
    homeDirectory = "/home/${user.username}";

    # Host-level packages, deliberately CLI-only. festie is a container, so
    # there is no base system underneath it and nothing that could render a
    # GUI — everything graphical that ninezeroes carries (kitty, vscode,
    # chrome, spotify, vlc, krita, ...) is intentionally absent, as is
    # texliveFull. The image has to stay small enough to pull onto the homelab
    # quickly, and every one of these has to justify its closure.
    packages = with pkgs; [
      # core userland — a Nix container ships with none of this
      coreutils
      findutils
      diffutils
      gnugrep
      gnused
      gawk
      gnutar
      gzip
      which
      less
      procps
      # `clear`, `tput`, `reset`, `infocmp` — and, just as importantly, the
      # terminfo database none of them work without. ninezeroes and trueswiftie
      # both get this from the system underneath them; a standalone home-manager
      # profile has no system, so festie had neither the binaries nor a terminfo
      # entry for the TERM tmux hands its panes. `clear` was simply not on PATH,
      # and anything else that queries terminfo (less, fzf, vim redraw) was
      # working off defaults rather than the real terminal description.
      ncurses
      zip
      unzip
      # TLS trust store; the image entrypoint points SSL_CERT_FILE at this
      cacert

      # version control (git and tmux themselves come from ../../configs)
      gh
      git-lfs
      difftastic

      # search & navigation
      ripgrep
      fd
      fzf
      tree

      # configs/fish runs `atuin init fish` at startup and configs/atuin
      # restores its sync key, but neither installs the binary — ninezeroes
      # happens to carry it in its own host list, so the dependency is easy to
      # miss until every shell opens with "Unknown command: atuin".
      atuin

      # data wrangling
      jq
      yq

      # network
      curl
      wget
      openssh
      openssl
      inetutils # telnet, ping, ...
      bind # dig, ...

      # cloud & kubernetes. All three providers, deliberately — this used to be
      # AWS-only, on the reasoning that gcloud and azure-cli are ~1GB each and
      # should wait for something to actually need them. mic is that something:
      # festie is where it gets used most, and half of it is unusable without
      # these.
      #
      # Concretely, `mic switch <cluster>` shells out to the provider CLI to
      # fetch credentials — `gcloud container clusters get-credentials` for GKE,
      # `az aks get-credentials` for AKS — so without them every GCP and Azure
      # cluster in `mic check` can only ever show ✗, and the clusters
      # themselves are unreachable. Roughly half of Lyric's fleet is on those
      # two providers.
      awscli2
      # Nix rather than the CLI's own installer: it bundles its own Python, and
      # withExtraComponents lets the GKE auth plugin be declared instead of
      # `gcloud components install` at activation. kubectl cannot talk to a GKE
      # cluster without that plugin, so gcloud alone would get us a kubeconfig
      # we couldn't use. Same form hosts/trueswiftie already uses.
      (google-cloud-sdk.withExtraComponents [ google-cloud-sdk.components.gke-gcloud-auth-plugin ])
      azure-cli
      # AWS SSM, for reaching BYOC lyriclets. mic's kubeconfig fetch itself only
      # needs the plain SSM API (send-command / get-command-invocation, no
      # plugin), but `mic doctor` checks for this binary and an interactive
      # `aws ssm start-session` genuinely requires it — so having it here is the
      # difference between doctor reporting a clean bill and a permanent ○.
      ssm-session-manager-plugin
      kubectl
      kubernetes-helm
      kustomize

      # languages & runtimes
      python3
      nodejs
      go

      # misc dev
      shellcheck
      nixpkgs-fmt
      sqlite

      # secrets — configs/pass and configs/gopass expect these to exist
      gnupg
      gopass
      passExtensions.pass-update

      # A browser, on the box whose package list opens by saying it carries no
      # GUI. The exception is deliberate and narrow: the
      # automate-mic-doctor-refresh skill refreshes expired AWS/GCP/Azure CLI
      # sessions by driving a consent screen, and `mic doctor` is otherwise
      # unfinishable here — every provider login ends at a page somebody has to
      # click. Nothing renders to a human; Chrome talks to Xvfb and the agent
      # reads the accessibility tree.
      #
      # Verified on festie 2026-09-08: navigator.webdriver false, and
      # accounts.google.com serves the real sign-in page rather than "this
      # browser may not be secure".
      #
      # google-chrome, not chromium: Google's sign-in risk engine is measurably
      # friendlier to a stock Chrome build, and the skill's whole premise is
      # not tripping that engine. Unfree, which is already allowed for this
      # host in flake.nix (claude-code needs it too).
      google-chrome
      # Xvfb, for the display Chrome needs. This is the xorg-server package
      # rather than xvfb-run on purpose: xvfb-run does not put Xvfb on PATH,
      # and the skill needs ONE long-lived X server shared by every command.
      # Wrapping each command in xvfb-run tears the server down when that
      # command exits and kills the browser with it — the sequence the skill is
      # built on then loses all state between steps.
      xorg-server

      # The agents Paseo runs besides Claude Code. Claude Code and Codex come
      # from npm, pinned by agentfest's chart, because their client version
      # decides which models they offer. These two are not on npm (OpenCode 2
      # ships as GitHub releases, agy as a Google download), so they come from
      # here. Each signs in once, in a Paseo terminal: `opencode auth login`,
      # and `agy`, which prints a URL and asks for the code it shows.
      opencode
      antigravity-cli
      # uvx, which the Lyric Grafana MCP servers run through (configs/claude).
      uv
    ];

    # OpenCode cannot upgrade a store install, so its update check would only
    # cost a request at every start.
    sessionVariables.OPENCODE_DISABLE_AUTOUPDATE = "true";
  };

  # The GPG key is passphrase-protected, and on a headless box that is the
  # difference between pass/gopass working and silently failing — including the
  # MCP servers that shell out to `pass show`.
  services.gpg-agent = {
    # pinentry-gnome3 has no display to draw on here, so the first decryption
    # would fail with no way to prompt. curses draws inside whatever tty is
    # asking, which is the tmux pane Codeman hands you.
    pinentry.package = pkgs.pinentry-curses;

    # Unlock once per container, not once every ten minutes. This machine is
    # meant to keep working while nobody is watching it, and a cache that
    # expires mid-run turns into an agent stuck on an invisible prompt.
    # 400 days; the practical lifetime is the pod's, since ~/.gnupg's agent
    # dies with it.
    defaultCacheTtl = 34560000;
    maxCacheTtl = 34560000;

    # No systemd user session in a container, so the agent's ssh socket never
    # comes up. ssh uses the explicit IdentityFile from configs/ssh instead,
    # and pointing SSH_AUTH_SOCK at a socket that will never exist only
    # produces confusing failures.
    enableSshSupport = false;
  };

  programs = {
    home-manager = {
      enable = true;
    };

    # No editor bootstrap on a headless box. Doom's first-run install clones
    # and byte-compiles well over a hundred packages, and because activation
    # gates the container's startup, that delay lands squarely between a fresh
    # volume and a usable terminal. Nothing here is going to open Emacs.
    doomEmacs = {
      enable = false;
    };

    htop = {
      enable = true;
      settings.color_scheme = 6;
    };

    password-store = {
      enable = true;
    };

    # Carried over from the laptop verbatim, so the agent gets the same skills
    # it has locally. Note that this makes container startup depend on an SSH
    # key that can read the agent-smith repo: the sync runs as a home-manager
    # activation step and `git clone` there is not fault-tolerant, so a missing
    # key fails activation rather than degrading. Flip to false for a first
    # smoke test if the key isn't mounted yet.
    claude-skills = {
      enablePrivate = true;
      privateRepo.url = "git@github.com:rounakdatta/agent-smith.git";
    };

    # The CLI the automate-mic-doctor-refresh skill drives Chrome through.
    # It was installed by hand on the laptop for months, which meant the skill
    # depended on a binary no host declared — so it simply was not here, and
    # its scripts failed with `exec: agent-browser: not found`. Pinned rather
    # than floating: the skill's documented screens, flags and JSON shapes were
    # verified against exactly this version.
    npm-packages.packages = [
      "agent-browser@0.37.0"
      # The Bitwarden CLI, for the homelab secrets work (the
      # create-missing-bitwarden-secrets-manually skill logs in with the API key
      # kept in pass). festie had it only as a hand install in ~/.npm-global,
      # which is exactly what a rebuilt machine does not get back.
      "@bitwarden/cli@2026.10.1"
    ];

    # Codeman is this machine's UI, and the cases it offers are the working
    # directories you actually land in. Declared here so a rebuilt festie comes
    # up pointing at ~/personal and ~/work rather than only at
    # ~/codeman-cases/<name> — the registry behind this is runtime state on the
    # PVC, so a link made by hand does not survive being deployed elsewhere.
    codeman = {
      enable = true;

      # The permission mode for every session started from the Codeman UI, and
      # (translated by configs/claude) for a bare `claude` too. This is THE knob:
      # Codeman passes it as a CLI flag, which outranks ~/.claude/settings.json,
      # so nothing on the Claude side can override or reveal it.
      #
      # Bypass because the entire point of this machine is work that finishes
      # while nobody is watching it, and a prompt waiting for an answer is the one
      # failure mode that costs the whole session. Defensible only because festie
      # is disposable: a container, one PVC, rebuilt from this repo, with Velero
      # backups behind it. It is NOT defensible on a laptop, and no other host
      # enables this module, so no other host gets it.
      #
      # The cost is real and worth naming: bypass also skips the protected-path
      # guards on .git and .claude, and the ingress in front of this pod resolves
      # to a public IP with Tinyauth as the only layer. A Tinyauth bypass now
      # yields an unprompted shell with a GPG key and cluster credentials, not a
      # classifier-guarded agent. Set to "auto" to trade latency for that margin.
      claudePermissionMode = "dangerously-skip-permissions";

      linkedCases = {
        personal = "${config.home.homeDirectory}/personal";
        work = "${config.home.homeDirectory}/work";
        # A case of its own rather than a directory to cd into after launching:
        # Codeman starts a session in the case directory, and both the skill set
        # and the MCP servers are resolved once at startup, so changing
        # directory afterwards picks up neither. configs/claude gives this path
        # its own .mcp.json for the same reason.
        byoc = "${config.home.homeDirectory}/work/byoc";
      };
    };

    # Claude Code's MCP servers, skills and instructions for the other agents
    # Paseo runs here: Codex, OpenCode and Antigravity (configs/agents).
    agentToolchain.enable = true;

    # Paseo is the UI of the agentfest computer, the Codeman successor built
    # from this same profile. (festie itself stays on its pinned 0.1.x image,
    # which never sees this.) Everything below is host-side state, which is
    # what makes the phone and the desktop app start agents identically: both
    # read it from the daemon.
    paseo = {
      enable = true;

      # On top of the agent defaults every host gets (configs/paseo/defaults.nix).
      settings = {
        # By absolute path, so that a copy agy's self-updater drops somewhere
        # on PATH can never replace the pinned one.
        # `acp` is part of it: since 0.17 Paseo speaks ACP to agy, and an
        # override replaces its whole default command, ["agy" "acp"]. Plain agy
        # never answers, and the provider shows as an error.
        agents.providers.antigravity.command = [ "${antigravity-cli}/bin/agy" "acp" ];

        # A chat cut off mid-turn by a restart, a crash or a reboot carries on
        # by itself: Paseo's own restart recovery sends it this prompt once the
        # daemon (and its plugins) are back. It takes only chats that were
        # running, never one waiting on you, nor Paseo Hub's daemon-run agents.
        # hopkins' task runs take it as the run working again.
        agents.resumeOnStartup = true;
        agents.resumePrompt = builtins.concatStringsSep " " [
          "Paseo restarted and cut your last turn off. Pick the work up where it stopped:"
          "first check what had already happened (files, commits, running jobs, messages sent,"
          "anything irreversible such as a payment or a deploy), so nothing is done twice;"
          "then carry on to the end."
        ];

        # Codex reads instructions and skills from its project root down to
        # the session's directory. The root is the nearest directory holding
        # .agents-root, which configs/agents puts in ~/personal and ~/work, so
        # a session in a repository below them still gets their AGENTS.md and
        # skills, as Claude Code does; a repository's own CLAUDE.md is read
        # where it has no AGENTS.md.
        #
        # Effort max for every model that offers it, as Claude runs Opus at
        # max; the model stays Codex's own default for the account (its newest),
        # so a new release needs no change here. Paseo reads both from Codex's
        # config, so the apps preselect them too.
        agents.providers.codex.command = [
          "codex"
          "-c"
          ''project_root_markers=[".agents-root"]''
          "-c"
          ''project_doc_fallback_filenames=["CLAUDE.md"]''
          "-c"
          ''model_reasoning_effort="max"''
        ];
      };

      # The sidebar, in place of Codeman's cases. byoc is deliberately not a
      # project here: it is not needed going forward.
      projects = {
        personal = "${config.home.homeDirectory}/personal";
        work = "${config.home.homeDirectory}/work";
      };

      # Codeman's one cron job, carried over. It ran every 600 minutes; cron
      # cannot say that evenly, so it is every 8 hours instead, keeping the
      # 01:00 run the prompt mentions. Each run only refreshes what has expired,
      # so an extra run costs nothing. It starts in ~/work, where the skill is
      # installed (agent-smith roots = ~/work), not in byoc.
      schedules.lyric-mic-doctor-refresh = {
        cron = "0 1,9,17 * * *";
        timezone = "Asia/Kolkata";
        cwd = "${config.home.homeDirectory}/work";
        provider = "claude/claude-opus-5-5";
        mode = "bypassPermissions";
        thinking = "max";
        prompt = builtins.concatStringsSep " " [
          "Use the lyric-automate-mic-doctor-refresh skill."
          "Run scripts/cloud-auth-status.sh first and refresh ONLY what it reports expired."
          "Leave healthy providers alone."
          "Do AWS before GCP: AWS needs no 2FA while the profile's Google session is live,"
          "so it is the part that can finish unattended."
          "Some runs fire while I am asleep (01:00)."
          "If a step needs me — a 2FA code, a captcha, or a locked GPG keyring"
          "(ask me to run festie-unlock in a Paseo terminal) — ask once, plainly,"
          "naming which app the code is from."
          "If I do not reply, do not wait or retry in a loop: finish whatever else you can,"
          "then exit and say what was left."
          "At 2FA prefer \"Try another way\" -> Google Authenticator over the phone-tap prompt;"
          "the tap number rotates and I may reply late."
          "Never set MIC_AUTH_HEADLESS."
          "Finish with the status check, report before/after."
        ];
      };

      # Third-party code that runs unsandboxed as this user, so pinned to
      # versions whose server code was read. paseo-beads (omercnet, MIT) only
      # reads; pr-radar (omercnet, MIT) reads, and writes only on a click.
      # Each app checks requirements.paseo against its OWN version, and the
      # apps update themselves ahead of this daemon: a plugin whose range stops
      # at the daemon's minor vanishes from the apps (it did at app 0.17.4).
      plugins = {
        # Open pull requests you wrote or were asked to review, sorted by who
        # has to act next. Runs `gh search prs`, `gh search issues`, `gh api
        # user` and one GraphQL query, with the gh login already on PATH.
        pr-radar = {
          npm = "@omercnet/paseo-pr-radar";
          # 4.0.0, for Paseo 0.20.3+ (daemon and apps). Unprompted it only
          # reads, from GitHub; only a click in its Start-agent dialog does git
          # clone, fetch and worktree under its source folder (~/src unless
          # set), and runs a routing script if one is set (none is). New in 4:
          # opt-in "needs you" notifications that poll GitHub every 2 min (left
          # off), and a githubHost setting (left empty).
          version = "4.0.0";
          integrity = "sha512-4t3r0iAJ1EM3KHIAQc95lKtloLRdOr8JvP8AAvqoyWDJ5+bw2JHakOlmv0phhldEgspZbtPEnyCGggNaw+8CdA==";
        };
        # Each workspace's Beads queue, through `bd --readonly`, from the
        # trackers declared in `beads` below.
        # Ours, in configs/paseo/plugins: Claude Code's MCP servers for Codex
        # agents, picked by their working directory (see configs/agents).
        agent-mcp.src = ../../configs/paseo/plugins/agent-mcp;
        # Ours too: Claude Code's memory for Codex agents (the same folder,
        # read and written the same way), and, after a chat moves between
        # Claude Code and Codex, its earlier transcripts for whichever agent
        # now has it. Needs Paseo 0.21, where a chat can switch provider.
        agent-context.src = ../../configs/paseo/plugins/agent-context;
        paseo-beads = {
          npm = "@omercnet/paseo-beads";
          # 4.0.0, for Paseo 0.20+: its server half is byte-identical to 3.1.3's;
          # the app half gains tabs, badges and a composer pill.
          version = "4.0.0";
          integrity = "sha512-RfFlK7FduDxr3NSpoa43+TLaFTGAXo0ESjisb10jnPtWzjJcoeXxqettt4WdoNrYMJcGP3GN92Z4+w180yN2Qw==";
        };
        # Both Claude orgs behind every chat (ChoqueCastroLD, MIT). A
        # workspace's chats run with CLAUDE_CONFIG_DIR set to a link the plugin
        # repoints, so they change account without a restart. It writes the
        # logins in ~/.claude, ~/.claude.json and ~/.claude-<name>, and sends
        # each token only to api.anthropic.com. Not on npm: pinned to the 1.7.0
        # commit that was read, with the fixes two orgs of one person need
        # (the patch says which).
        seamless-claude-accounts.src = pkgs.applyPatches {
          name = "paseo-seamless-claude-accounts-1.7.0";
          src = pkgs.fetchFromGitHub {
            owner = "ChoqueCastroLD";
            repo = "paseo-seamless-claude-accounts";
            rev = "9db99b1fadb824979ccfb74053a27bdda7674bff";
            hash = "sha256-4MlH2jazj+Jh/wGsQTaBvy6+lLJDwfR0/tidir4maPw=";
          };
          patches = [ ../../configs/paseo/plugins/seamless-claude-accounts.patch ];
        };
        # Ours (rounakdatta/hopkins, MIT): reminders said to any agent come back
        # at the right moment in one "hopkins" conversation, plus daily notes,
        # open loops noticed in conversations, tasks done at a time ("at 8pm, do
        # my web check-in") that retry wisely, check-ins (Yes / Not today, or a
        # mood slider) and repeats that stop once a check holds. Needs Paseo
        # 0.16.1 or later. Its server runs a localhost MCP server for the
        # agents and calls the model endpoint kept with its key in
        # ~/.paseo/plugin-data/hopkins/llm-key; nothing else leaves the host.
        # Pinned to a release commit.
        hopkins.src = pkgs.fetchFromGitHub {
          owner = "rounakdatta";
          repo = "hopkins";
          rev = "b1a940af052125fe7c12c4ef351c3159cecdec9b"; # v0.5.3: fast and lean, one language (hopkins#10); includes 0.5.2 and 0.5.1
          hash = "sha256-W5Eg4GHXfwlILD0bu2N9h+j0pi9KP7KSsBBVDZPSbvg=";
        };
      };

      # A tracker for each project above (personal, work), kept outside them.
      beads = {
        enable = true;
        package = beads;
      };
    };

    # Asia/Kolkata, and the zoneinfo needed to mean it. festie has no NixOS layer
    # to carry `time.timeZone`, and no zoneinfo database at all, so until now
    # `date` answered in UTC for every TZ it was given -- silently. See the module.
    timezone = {
      enable = true;
      zone = "Asia/Kolkata";
    };

    # The Vikunja CLI, and the reason this host has it: Codeman sessions are
    # where todos actually get filed, by talking to an agent rather than by
    # opening the web UI. Enabled only here — the laptop would need a different
    # server URL anyway, since the public hostname is behind tinyauth and
    # answers a Bearer token with 401.
    #
    # The IDs are this account's real ones, discovered from the API rather than
    # assumed: 5 is Life (already the account's default_project_id), 20 its
    # Kanban view, and 5 the "Backlog" column that view ships with — which veans
    # already treats as an alias for `todo`, so nothing new is created on a board
    # I actually look at.
    veans = {
      enable = true;
      server = "http://vikunja.apps.svc.cluster.local:3456";
      projectId = 5;
      viewId = 20;
      todoBucketId = 5;
      username = "rounakdatta";
      userId = 1;
    };

    # `festie-doctor` — one command that says whether this container actually
    # converged. Worth shipping rather than remembering: the failure it detects
    # is silent by construction, and the entrypoint deliberately continues past
    # a broken activation so a healthy-looking pod proves nothing.
    festie-doctor = {
      enable = true;
    };

    # The PAT-over-HTTPS path is not deterministic on a container that boots
    # with a locked GPG key — see the option's description in configs/git. The
    # mounted SSH key needs no passphrase, so git uses that instead.
    githubOverSsh = {
      enable = true;
    };

    # configs/claude declares the notprod-lyric-deploy MCP server as
    # `command = "mic"` for ~/work, and that block is not platform-gated — so
    # it lands here too. Without this the server is declared and dead, which is
    # exactly what was happening. The laptop gets mic from the lyric-tech/mic
    # Homebrew tap instead; see configs/mic for why this host can't.
    lyric-mic = {
      enable = true;
    };

    # Lyric's aha CLI and its skills; see configs/aha. Bump `rev` to update.
    lyric-aha = {
      enable = true;
      rev = "7c97675ac5077e80eda689a984e82290ae82457d";
    };
  };
}
