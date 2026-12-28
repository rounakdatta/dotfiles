{ config, lib, pkgs, ... }:
let
  isDarwin = pkgs.stdenv.hostPlatform.isDarwin;
in
{
  programs.fish = {
    enable = true;

    # The environment, for every fish rather than only one at a prompt: a
    # script, `fish -c`, or a service started through a login shell (the
    # Paseo daemon, configs/paseo/service.nix) would otherwise run without the
    # Nix and Homebrew paths a terminal has.
    shellInit = ''
      set GOPATH $HOME/go
      set PATH $GOPATH/bin $PATH
      set PATH $HOME/.npm-packages/bin $PATH
      set PATH $HOME/.cargo/bin $PATH
      set EDITOR nvim
      # Store path, not /run/current-system/sw/bin/fish -- that only exists
      # where a NixOS or nix-darwin system profile does, so on festie every
      # fish session had $SHELL pointing at a file that was not there.
      set SHELL ${pkgs.fish}/bin/fish
      set XDG_DATA_HOME /run/current-system/sw/share/X11

      set NIXPKGS_ALLOW_UNFREE 1

      # Chrome reads TZ from the environment rather than the NixOS-level setting,
      # so it needs to be exported, not just set: a bare `set` makes a shell-local
      # variable that no child process ever sees. -gx also means this is one
      # declaration rather than a second, quieter opinion -- hosts with no system
      # layer get the same value from configs/timezone, which ships the zoneinfo
      # database that makes any of it resolvable in the first place.
      set -gx TZ Asia/Kolkata

      set -gx LC_ALL en_US.UTF-8
      set -gx LANG en_US.UTF-8
    '' + lib.optionalString isDarwin ''

      # this is needed, otherwise darwin-rebuild wouldn't be in PATH
      fish_add_path --prepend --global "$HOME/.nix-profile/bin" /nix/var/nix/profiles/default/bin /run/current-system/sw/bin
      set PATH $PATH /etc/profiles/per-user/${config.home.username}/bin
      set PATH $PATH /opt/homebrew/bin
      set PATH $PATH /opt/homebrew/opt/node@18/bin
      set PATH $PATH /Applications/Obsidian.app/Contents/MacOS
      # Homebrew links `paseo` too, but an upgrade that fails halfway takes the
      # link with it (17 Dec 2026), and the Paseo daemon can't start without it.
      set PATH $PATH /Applications/Paseo.app/Contents/Resources/bin
      set JAVA_HOME /usr/libexec/java_home
      set ANDROID_HOME /opt/homebrew/share/android-commandlinetools
      set PATH $ANDROID_HOME/platform-tools $ANDROID_HOME/cmdline-tools/latest/bin $PATH
      set PASSWORD_STORE_DIR /Users/${config.home.username}/.password-store
    '';

    # What only a person at a prompt needs.
    interactiveShellInit = ''
      if [ -n "$TMUX_PANE" ]
        set HISTFILE $HOME/.local/share/fish/fish_history_tmux_$TMUX_PANE
      end

      set -U fish_color_autosuggestion      brblack
      set -U fish_color_cancel              -r
      set -U fish_color_command             brgreen
      set -U fish_color_comment             brmagenta
      set -U fish_color_cwd                 green
      set -U fish_color_cwd_root            red
      set -U fish_color_end                 brmagenta
      set -U fish_color_error               brred
      set -U fish_color_escape              brcyan
      set -U fish_color_history_current     --bold
      set -U fish_color_host                normal
      set -U fish_color_match               --background=brblue
      set -U fish_color_normal              normal
      set -U fish_color_operator            cyan
      set -U fish_color_param               brblue
      set -U fish_color_quote               yellow
      set -U fish_color_redirection         bryellow
      set -U fish_color_search_match        'bryellow' '--background=brblack'
      set -U fish_color_selection           'white' '--bold' '--background=brblack'
      set -U fish_color_status              red
      set -U fish_color_user                brgreen
      set -U fish_color_valid_path          --underline
      set -U fish_greeting
      set -U fish_pager_color_completion    normal
      set -U fish_pager_color_description   yellow
      set -U fish_pager_color_prefix        'white' '--bold' '--underline'
      set -U fish_pager_color_progress      'brwhite' '--background=cyan'

      alias vim="nvim"

      atuin init fish --disable-up-arrow | source
    '';
    plugins = [
      {
        name = "nvm";
        src = pkgs.fetchFromGitHub {
          owner = "jorgebucaran";
          repo = "nvm.fish";
          rev = "0e0b21d0b4249ca2b5890d2a2d5b1a14256555eb"; # 3.1.0
          sha256 = "kZeMx1hWuH9aH/+lSjWGCXlEYNxFZGDesowN0So3Og8=";
        };
      }
    ];
    functions = {
      fish_prompt = ''
        # special treatment just for nix-develop shells
        if set -q IN_NIX_DEVELOP_SHELL
          echo -n "[NIX-DEVELOP] "
        end

        set_color $fish_color_cwd
        echo -n (basename $PWD)
        set_color normal
        set -g _fish_git_prompt_showupstream auto
        echo -n (fish_git_prompt) ' $ '
      '';
    };
  };
}
