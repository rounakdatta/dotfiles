{ config, pkgs, lib, user, ... }:
{

  imports = [
    ../../configs
  ];

  home = {
    stateVersion = "23.05";

    packages = with pkgs; [
      coreutils
      zip
      unzip
      tmux
      sqlite
      ripgrep
      openssl
      postgresql
      inetutils
      bind
      fzf
      difftastic
      nushell
      atuin
      mpv
      python3
      jq
      yq
      qbittorrent
      wget
      dive
      ffmpeg
      shellcheck
      nixpkgs-fmt
      texliveFull
      pyenv
      uv
      poppler
      # nix tooling, mostly for LSP stuff, requested by Zed
      nixd
      nil

      # rust toolchain backing programs.cargo-packages; `cargo install` builds
      # from source, so it leans on the system linker (Xcode CLT) for the cc step
      cargo
      rustc

      # google cloud sdk via nix (not the brew cask): bundles its own python so
      # gcloud never trips over macOS's system python 3.9, and lets us declare
      # the gke auth plugin instead of `gcloud components install` at activation.
      (google-cloud-sdk.withExtraComponents [ google-cloud-sdk.components.gke-gcloud-auth-plugin ])

      # kubernetes related packages
      kubernetes-helm
      kind
      k9s

      ansible

      # password store related packages
      gopass
      gopass-jsonapi
      passExtensions.pass-update

      # macOS has pbcopy/pbpaste, nevertheless
      xsel
      # getting currently playing media information
      # playerctl

      # nixpkgs removed nodePackages; the CLI is a top-level package now
      bitwarden-cli
    ];
  };

  # Ensure GNU coreutils (readlink -e) is used during Home Manager activation
  home.activation.prependCoreutils = lib.hm.dag.entryBefore [ "linkGeneration" ] ''
    export PATH=${pkgs.coreutils}/bin:$PATH
  '';

  # Ensure scripts that call `find -printf` get GNU find on macOS
  home.activation.prependGNUFind = lib.hm.dag.entryBefore [ "linkGeneration" ] ''
    export PATH=${pkgs.writeShellScriptBin "find" ''
      exec /opt/homebrew/bin/gfind "$@"
    ''}/bin:$PATH
  '';

  # Ensure scripts that call `readlink -e` get GNU readlink on macOS
  home.activation.prependGNUReadlink = lib.hm.dag.entryBefore [ "linkGeneration" ] ''
    export PATH=${pkgs.writeShellScriptBin "readlink" ''
      exec /opt/homebrew/bin/greadlink "$@"
    ''}/bin:$PATH
  '';

  programs = {
    fish = {
      enable = true;
    };

    # Lyric's aha CLI and its skills; see configs/aha. Bump `rev` to update.
    lyric-aha = {
      enable = true;
      rev = "7c97675ac5077e80eda689a984e82290ae82457d";
    };

    htop = {
      enable = true;
      settings.color_scheme = 6;
    };

    home-manager = {
      enable = true;
    };

    password-store = {
      enable = true;
    };

    claude-skills = {
      enablePrivate = true;
      privateRepo.url = "git@github.com:rounakdatta/agent-smith.git";
    };

    npm-packages.packages = [
      "bengaluru-transit"
    ];

    go-packages.packages = [
      "github.com/blacktop/mcp-tts@latest"
    ];

    cargo-packages.packages = [
      "--git https://github.com/fu5ha/zed-workspaces"
    ];

    # A Paseo daemon here as well as on festie, so the phone and the desktop
    # app can start agents on this Mac, with its tools and logins. Agents get
    # the defaults every host shares (configs/paseo/defaults.nix); Claude stays
    # on Paseo's Auto mode here, bypass being a profile away.
    paseo = {
      enable = true;
      service.enable = true;
      netbird.enable = true; # the phone gets here over the VPN, not Paseo's relay
      projects = {
        personal = "${config.home.homeDirectory}/personal";
        work = "${config.home.homeDirectory}/work";
      };
    };
  };
}
