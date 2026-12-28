{ pkgs, config, lib, ... }:
{
  system.stateVersion = 5;

  environment = {
    # this is so that fish gets added to /etc/shells
    shells = [
      pkgs.fish
    ];

    # these are installed globally to /Applications/Nix Apps/
    systemPackages = with pkgs; [
      fish
      kitty
    ];
  };

  homebrew = {
    enable = true;
    # disabling quarantine would mean no stupid macOS do-you-really-want-to-open dialogs
    # caskArgs.no_quarantine = true; # no quarantine is dead
    onActivation = {
      autoUpdate = true;
      upgrade = true;
      # Homebrew converges on this file: anything installed but not declared
      # here is uninstalled on switch (nix-darwin passes --force-cleanup).
      # --force-cleanup also resets brew's trust store to what the Brewfile
      # declares, which is why every third-party tap below is trusted. Before
      # nix-darwin could declare that, the reset dropped their trust, the final
      # `brew cleanup` refused to load their casks and activation aborted, so
      # this had to stay "none". zap would also delete app data, and needs
      # Full Disk Access.
      cleanup = "uninstall";
      extraFlags = [ "--verbose" ];
    };

    # taps to open, let packages rain. All trusted: Homebrew refuses to load
    # formulae/casks from untrusted third-party taps (docs.brew.sh/Tap-Trust),
    # and if it's in this file, we vouch for it.
    taps = map (tap: (if builtins.isString tap then { name = tap; } else tap) // { trusted = true; }) [
      "FairwindsOps/tap"
      "rajatjindal/tap"
      "metalbear-co/mirrord"
      "cue-lang/tap"
      {
        name = "lyric-tech/mic";
        clone_target = "git@github.com:lyric-tech/mic.git";
      }
      "guumaster/tap"
      "rana-gmbh/netfluss"
      "oven-sh/bun"
      "netbirdio/tap"
    ];

    # `brew list <>` can help pinpoint package name
    # for both ordinary packages and casks
    brews = [
      "coreutils"
      "findutils"
      "curl"
      "awscli"
      "mas"
      "pinentry-mac"
      "watch"
      "apktool"
      "node@18"
      "yarn" # the JS package manager, not the hadoop scheduler
      "azure-cli"
      "tree"
      "wimlib" # required when dealing with Windows installation archives
      {
        name = "syncthing";
        start_service = true;
        restart_service = "changed";
      }
      "go"
      "FairwindsOps/tap/rbac-lookup"
      "eksctl"
      "rajatjindal/tap/modify-secret"
      "rga" # powerful tool like ripgrep, but within files
      "colima" # lightweight container runtime
      "lima-additional-guestagents"
      "qemu" # this is required for multi-arch container builds
      "git-delta"
      "kubectl"
      "asciinema"
      "agg"
      "azcopy"
      "gemini-cli"
      "metalbear-co/mirrord/mirrord"
      "opencode"
      "gh"
      "yt-dlp"
      "oven-sh/bun/bun"
      "kubectx"
      "lyric-tech/mic/mic"
      "guumaster/tap/hostctl"
      "googleworkspace-cli"
      # Drives Chrome for the automate-mic-doctor-refresh skill, which finishes
      # the browser half of `mic doctor` without handing over the terminal.
      # This was installed by hand for months, so the skill depended on a
      # binary no host declared and simply did not exist on festie. Declared on
      # both hosts now; festie gets it from npm, same version.
      "agent-browser"
    ];

    casks = [
      "visual-studio-code"
      "google-chrome"
      # greedy: brew skips casks that update themselves, but this one sat on
      # 33.0.5 from June to December 2026. That version never notices files
      # added from elsewhere to folders created on this Mac, so "Always keep
      # downloaded" silently missed them.
      {
        name = "nextcloud";
        greedy = true;
      }
      "vlc"
      "etcher"
      "bluesnooze"
      "brave-browser"
      "chromium"
      "dbeaver-community"
      "docker-desktop"
      "firefox"
      # gcloud-cli intentionally lives in home.nix as the Nix `google-cloud-sdk`
      # package: it bundles its own Python (macOS system python 3.9 is too old
      # for gcloud) and lets us declare the gke-gcloud-auth-plugin component.
      "gpg-suite"
      "keka"
      "krita"
      "microsoft-office"
      "scroll-reverser"
      "slack"
      "spotify"
      "sublime-text"
      "bitwarden"
      "mullvad-vpn"
      "google-earth-pro"
      "calibre"
      "hiddenbar"
      "obsidian"
      "mongodb-compass"
      "stremio"
      "zoom"
      "steam"
      "jdownloader"
      # coding will never be the same again
      "cursor-cli"
      "zed"
      "claude-code@latest"
      "claude"
      "codex"
      "codex-app"
      "antigravity"
      "antigravity-cli" # agy, its terminal agent
      "cap"
      "temurin@21"
      "zulu@8" # native arm64 Java 8 for legacy Swing apps like the TDS RPU; temurin@8 is Intel-only
      "android-commandlinetools"
      "flutter"
      "handy" # fast, fast STT
      "vysor"
      # r/LocalLLaMA ftw. Llama, formerly LlamaBarn (ggml-org/Llama-macOS).
      # greedy: brew skips casks that update themselves, but the app's updater
      # can't cross the rename, so without it LlamaBarn stays on 0.31.1 forever.
      {
        name = "llama-app";
        args = {
          appdir = "~/Applications";
        };
        greedy = true;
      }
      "google-drive"
      "rana-gmbh/netfluss/netfluss"
      "alienator88-sentinel"
      "netbirdio/tap/netbird-ui" # Lyric's NetBird VPN; pulls in the netbird CLI. Sign-in is lyric-tools' netbird-setup.sh
    ];

    # Paseo: desktop + phone front-end for the Claude Code / Codex / OpenCode
    # agents; links the paseo CLI too. Pinned, because it updates itself and a
    # brew upgrade is what takes the daemon down. Homebrew 7 upgrades such
    # casks on every switch, and an upgrade first runs the cask's uninstall
    # steps: quit the app, `paseo daemon stop --force`, which ends every
    # running agent. On 21 Dec 2026 the upgrade then failed on a backup a
    # failed upgrade had left in the Caskroom on 17 Dec, took the `paseo` link
    # with it, and launchd could not start the daemon again. nix-darwin's cask
    # options have no pin, hence the raw Brewfile line.
    extraConfig = ''
      cask "paseo", pin: true, trusted: true
    '';

    # `mas search <>` can help pinpoint package name
    masApps = { };

  };

  # Keep BetterDisplay at 4.0.4 across Homebrew upgrades.
  programs.dmg-apps."BetterDisplay" = {
    url = "https://files.catbox.moe/z54x4j.dmg";
    hash = "sha256-0iH3kTUE6B8ZLxpWZbkQwsgwsZp1v9Ugbm5Vm1bc65A=";
    teamId = null; # This build has no Apple Developer ID.
  };
}
