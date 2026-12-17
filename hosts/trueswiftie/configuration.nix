{ inputs, config, pkgs, lib, user, ... }:

{
  nix.settings = {
    # this is required because flakes hasn't graduated into a stable feature yet
    experimental-features = [ "nix-command" "flakes" ];
  };

  nix.gc = {
    automatic = true;
  };

  # nix-daemon is now managed automatically by nix-darwin

  # Fix for GID mismatch after nix-darwin upgrade: nix-darwin's default nixbld
  # GID moved from 30000 to 350. Pin to 350 to match the group already on the
  # system; the stale 30000 pin aborted activation with a GID mismatch.
  ids.gids.nixbld = 350;

  # Set primary user for Homebrew and other user-specific options
  system.primaryUser = user.username;

  networking.hostName = "trueswiftie";
  networking.computerName = "trueswiftie"; # the name in System Settings and AirDrop, which hostName leaves alone

  users.users.${user.username} = {
    # workaround for https://github.com/nix-community/home-manager/issues/4026
    home = "/Users/${user.username}";
    packages = with pkgs; [
      git
    ];
    shell = pkgs.fish;
    ignoreShellProgramCheck = true;
  };

  # Allow unfree packages
  nixpkgs.config.allowUnfree = true;

  services.tailscale.enable = true;

  services.nextdns = {
    enable = true;
    arguments = [ "-config" "379869" ]; # yeah feel free to use mine, just drop me a line that you're
  };

  # Paseo's port answers this Mac and NetBird (utun100) and nothing else,
  # whatever address the daemon listens on; see configs/paseo/netbird.nix.
  # pf.conf evaluates every com.apple/* anchor, so these rules load beside
  # macOS's own. `no state` keeps connections that are already open when they
  # load. Path and label are those of lyric-tools' remote-agents-setup.sh, so
  # that its `check` finds them.
  environment.etc."lyric/agent-ports.pf".text = ''
    pass in quick on lo0 proto tcp to any port 6767 no state
    pass in quick on utun100 proto tcp to any port 6767 no state
    block drop in quick proto tcp to any port 6767
  '';
  launchd.daemons.agent-ports = {
    command = "/sbin/pfctl -E -a com.apple/lyric-agent-ports -f ${config.environment.etc."lyric/agent-ports.pf".source}";
    serviceConfig = {
      Label = "tech.lyric.agent-ports";
      RunAtLoad = true;
    };
  };

  # TODO: generalize the username here
  system.activationScripts.postActivation.text = ''
    chsh -s /run/current-system/sw/bin/fish ${user.username}

    # Android SDK setup must run *after* Homebrew (the `homebrew` activation
    # phase runs before `postActivation` but after `extraActivation`), because
    # `sdkmanager` ships with the `android-commandlinetools` cask. Guarded so a
    # first-time rebuild (before the cask exists) never aborts the whole switch.
    # SDK installs to /opt/homebrew/share/android-commandlinetools by default.
    if [ -x /opt/homebrew/bin/sdkmanager ]; then
      yes | /opt/homebrew/bin/sdkmanager --licenses || true
      /opt/homebrew/bin/sdkmanager --install "platform-tools" "platforms;android-36" "build-tools;36.0.0" "cmdline-tools;latest" || true
    fi
  '';

  system.activationScripts.extraActivation.text = ''
    # there's no going back from Apple Silicon. Only when Rosetta is missing:
    # softwareupdate reinstalls it on every switch otherwise, printing Apple's
    # "Package Authoring Error" and the license banner each time.
    if ! /usr/bin/arch -x86_64 /usr/bin/true 2>/dev/null; then
      softwareupdate --install-rosetta --agree-to-license
    fi
  '';
}
