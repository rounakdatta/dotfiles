{ lib, ... }:

# The work computer: festie, on a machine that belongs to someone else. It has
# the same tools, skills and notes, and nothing that opens a door at home.
# Passwords and signed-in browsers stay there; home lends them while it is
# connected (configs/lend), and this computer cannot call home by itself.

{
  programs = {
    borrow.enable = true;
    lend.enable = lib.mkForce false;

    # Two keys of its own: one signs commits, one reads agent-smith. For GitHub
    # itself it has home's `gh` sign-in (Rounak's choice, 30 Dec 2026), which
    # reaches the repositories that run home as well: rule.md tells agents to
    # leave those alone.
    git = {
      signing = {
        format = lib.mkForce "ssh";
        key = lib.mkForce "~/.ssh/signing";
      };
      settings = {
        url = lib.mkForce { "https://github.com/".insteadOf = [ "git@github.com:" "ssh://git@github.com/" ]; };
        credential."https://github.com".helper = "!gh auth git-credential";
      };
    };
    ssh.settings."agent-smith" = {
      HostName = "github.com";
      User = "git";
      IdentityFile = "~/.ssh/agent-smith";
      IdentitiesOnly = true;
    };
    claude-skills.privateRepo.url = lib.mkForce "git@agent-smith:rounakdatta/agent-smith.git";

    # It has room for its own heavy commands, and work stays on it.
    offload.enable = lib.mkForce false;

    # There is no keyring here to look after.
    festie-doctor.enable = lib.mkForce false;

    paseo.projects = lib.mkForce { work = "/home/rounak/work"; };
  };

  # These bring a computer of mine its GPG key and the history of every shell. Neither comes here.
  home.activation = lib.genAttrs [ "importGpgKey" "trustOwnGpgKey" "restoreAtuin" ] (_: lib.mkForce (lib.hm.dag.entryAnywhere "")) // {
    # One hopkins for both computers, and home's is it. The one here keeps nothing: it passes on what
    # the chats here ask, and home's listens to it ("More than one computer" in its settings). It has
    # to know that from its first start, or it begins a list of its own.
    hopkinsOfHome = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
      settings="$HOME/.paseo/plugin-settings/hopkins/hopkins.json"
      if [ ! -e "$settings" ]; then
        run mkdir -p "$(dirname "$settings")"
        run cp ${builtins.toFile "hopkins.json" (builtins.toJSON { version = 1; values.useAnother = true; })} "$settings"
        run chmod 600 "$settings"
      fi
    '';
  };

  home.file.".claude/rules/this-computer.md".source = ./rule.md;
  home.file.".codex/AGENTS.md".text = builtins.readFile ./rule.md;
}
