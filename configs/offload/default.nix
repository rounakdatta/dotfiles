{ config, lib, pkgs, ... }:

# offload: agents' heavy commands run on whichever machine of the homelab has
# room, instead of all on the one the agents live on. See offload.py, and
# rule.md for what agents are told.
#
# This is only the near side. The far side is the same image, started as a
# worker by the agentfest chart: it finds this very command on its PATH.

let
  cfg = config.programs.offload;

  offload = pkgs.runCommand "offload" { buildInputs = [ pkgs.python3 ]; } ''
    install -D ${./offload.py} $out/bin/offload
    patchShebangs $out/bin
  '';
in
{
  options.programs.offload = {
    enable = lib.mkEnableOption "offload, which runs heavy commands on the machine with the most room";

    workers = lib.mkOption {
      type = lib.types.str;
      default = "";
      example = "workers.example:2222";
      description = "Where the other machines answer. Every address behind the name is one of them.";
    };

    hostKey = lib.mkOption {
      type = lib.types.str;
      default = "";
      description = "The public ssh host key they share.";
    };

    keepHere = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      description = "Folders whose contents never leave this machine.";
    };

    hint = lib.mkOption {
      type = lib.types.package;
      readOnly = true;
      default = pkgs.writeShellScript "offload-hint" (
        lib.concatMapStrings (folder: "case $PWD/ in ${folder}/*) exit ;; esac\n") cfg.keepHere
        + builtins.readFile ./hint.sh
      );
      description = "Claude Code hook that says so when a chat's commands used a lot of CPU here.";
    };
  };

  config = lib.mkIf cfg.enable {
    home.packages = [ offload pkgs.rsync ];
    xdg.configFile."offload.json".text = builtins.toJSON { inherit (cfg) workers hostKey keepHere; };

    # What agents are told: Claude Code and Codex load these into every session.
    # Claude Code also hears from the hint (configs/claude) when a command should
    # have gone elsewhere.
    home.file.".claude/rules/offload.md".source = ./rule.md;
    home.file.".codex/AGENTS.md".text = builtins.readFile ./rule.md;
  };
}
