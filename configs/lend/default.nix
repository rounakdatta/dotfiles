{ config, lib, pkgs, ... }:

# Two computers, one of which is not trusted with everything: home keeps what is
# private and lends it to the other one, over a connection only home opens.
# lend.py says what and how, rule.md what agents at home are told. programs.lend
# is home's side, programs.borrow the other one's.

let
  cfg = config.programs.lend;

  lend = pkgs.runCommand "lend" { nativeBuildInputs = [ pkgs.makeWrapper ]; } ''
    install -m 644 -Dt $out/lib/lend ${./.}/{lend,accounts,browser,gate,disk,far,moving,notes,paseo,spare}.py
    makeWrapper ${pkgs.python3}/bin/python3 $out/bin/lend --add-flags "-B $out/lib/lend/lend.py" \
      --prefix PATH : ${lib.makeBinPath [ config.programs.password-store.package pkgs.git pkgs.openssh ]}
    makeWrapper $out/bin/lend $out/bin/lent-chrome --add-flags chrome
  '';

  borrow = pkgs.runCommand "borrow" { buildInputs = [ pkgs.python3 ]; } ''
    install -D ${./borrow.py} $out/bin/pass
    install -D ${./borrow.py} $out/bin/gopass
    install -D ${./notes.py} $out/bin/lend-notes
    install -D ${./spare.py} $out/bin/lend-spare
    patchShebangs $out/bin
  '';
in
{
  options.programs = {
    lend = {
      enable = lib.mkEnableOption "lending this computer's passwords and browsers to another one of mine";

      disk = lib.mkOption {
        default = "";
        type = lib.types.str;
        description = "The entry with the key of the other one's disk, and what disk.py wants to know beside it.";
      };

      paseo = lib.mkOption {
        default = "";
        type = lib.types.str;
        description = "What Paseo here calls the other one (`paseo host`). It then gets there through the other one's door, not over the relay (paseo.py).";
      };

      browsers = lib.mkOption {
        default = { };
        description = "The browsers it lends.";
        type = lib.types.attrsOf (lib.types.submodule {
          options = {
            profile = lib.mkOption { type = lib.types.str; description = "Its profile folder."; };
            start = lib.mkOption { type = lib.types.str; description = "A command that starts it, through lent-chrome."; };
            asked = lib.mkEnableOption "lending it only for the time that `lend <its name> 8h` says";
          };
        });
      };

      closed = lib.mkOption {
        default = [ ];
        type = lib.types.listOf lib.types.str;
        description = "Sites that open this computer, or could be used to: no browser that is lent reaches them, nor what is below them.";
      };
    };

    borrow.enable = lib.mkEnableOption "the passwords of the computer that calls this one, instead of a store here";
  };

  config = lib.mkMerge [
    (lib.mkIf cfg.enable {
      home.packages = [ lend ];
      xdg.configFile."lend.json".text = builtins.toJSON { inherit (cfg) browsers closed disk paseo; };
      programs.ssh.includes = lib.mkIf (cfg.paseo != "") [ "~/.cache/lend/ssh_config" ];
      # What agents are told: Claude Code and Codex load these into every session.
      home.file.".claude/rules/lend.md".source = ./rule.md;
      home.file.".codex/AGENTS.md".text = builtins.readFile ./rule.md;
    })

    (lib.mkIf config.programs.borrow.enable {
      # In place of the real ones, wherever the profile brings them in.
      programs.password-store.package = lib.mkForce (lib.hiPrio borrow);
      programs.veans.passPackage = config.programs.password-store.package;
      home.activation.passwordStore = lib.mkForce (lib.hm.dag.entryAnywhere "");
    })
  ];
}
