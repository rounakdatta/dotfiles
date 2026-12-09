{ config, lib, pkgs, ... }:

# aha, Lyric's alert and observability CLI (lyric-tech/lyric-tools).
#
# Its skills (lyric-tech/claude-plugins-devops) come the way every other skill
# here does: agent-smith references them upstream (the aha-* entries, scoped
# to ~/work), and configs/claude-skills links them in, along with the
# ~/.claude/skill-assets/<skill> paths their scripts are called at.
# `aha skills install` is not used: it injects blocks that assume hooks this
# setup leaves out, installs into every session rather than ~/work, and is a
# second way of doing what agent-smith already does.
#
# Installed by activation, like configs/mic: both are private Lyric repos, and
# fetching them needs this user's own GitHub access, which a Nix build sandbox
# does not have.
#
# Pinned twice. `rev` pins aha's source, and the versions of its dependencies
# come from that commit's uv.lock rather than from whatever PyPI serves on the
# day. The second pin is not pedantry: a plain `uv tool install` pulled
# duckdb 2.x while the repo locks 1.5.x, and each writes cache files the other
# refuses to open ("database file version number 999").
#
# No secret is ever written to disk or exported. config.yaml carries
# `*_cmd: pass show …` and aha runs the command when it needs the secret
# (lyric-tools: aha/secret_ref.py).
#
# Nor are its Claude Code hooks: the SessionStart auto-updater (this module
# pins instead), the PreToolUse cloud guard (it only inspects commands that
# *start* with aws/az/gcloud, so `set -e; aws …` walks past it) and the Stop
# feedback hook.

let
  cfg = config.programs.lyric-aha;
  isLinux = pkgs.stdenv.hostPlatform.isLinux;
  isDarwin = pkgs.stdenv.hostPlatform.isDarwin;
  home = config.home.homeDirectory;

  stateDir = "${home}/.local/share/lyric-aha";
  srcDir = "${stateDir}/lyric-tools";
  venvAha = "${home}/.local/share/uv/tools/aha/bin/aha";
  venvPython = "${home}/.local/share/uv/tools/aha/bin/python";
  python = pkgs.python313;

  wrapper = pkgs.writeShellApplication {
    name = "aha";
    text = ''
      if [ ! -x "${venvAha}" ]; then
        echo "aha: not installed yet. Activate the dotfiles (configs/aha) to install it." >&2
        exit 78
      fi
    '' + lib.optionalString isLinux ''
      # duckdb's manylinux wheel links libstdc++, which a Nix-built Python cannot
      # find on its own ("ImportError: libstdc++.so.6").
      export LD_LIBRARY_PATH="${pkgs.stdenv.cc.cc.lib}/lib''${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    '' + ''
      exec "${venvAha}" "$@"
    '';
  };

  fleetRepos = {
    "helm-charts" = "git@github.com:lyric-tech/helm-charts-v2.git";
    "infra-config" = "git@github.com:lyric-tech/infra-config.git";
    "argocd-apps" = "git@github.com:Lyric-Engineering/argocd-apps.git";
  };

  profile = name: {
    keep = {
      url = "https://${name}-keep.lyric.tech";
      api_key_cmd = "pass show api-keys/lyric/keep-${name}";
    };
    grafana = {
      url = "https://${name}-grafana.lyric.tech";
      token_cmd = "pass show api-keys/${name}-grafana-lyric";
    };
    fleet = fleetRepos;
  };

  # Merged into ~/.config/aha/config.yaml rather than linked over it: aha writes
  # that file itself (`system clusters discover` records every cluster's
  # Grafana tenants and kube context there), so it cannot be a read-only link.
  declared = {
    default_profile = "notprod";
    profiles = {
      notprod = profile "notprod";
      prod = profile "prod";
    };
    defaults = {
      topology_fallback_cluster = "dev-control";
      topology_fallback_profile = "notprod";
      format = "table";
    };
  };

  # Declared keys win, everything else (discovered clusters, the runbook portal
  # block `aha system init --runbooks-only` writes) is kept. Where a section
  # declares `x_cmd`, any older `x` / `x_env` is dropped: aha prefers those to
  # the command, so a stale token left by a hand install would otherwise win.
  mergeConfig = pkgs.writeText "aha-merge-config.py" ''
    import json, os, sys, tempfile
    import yaml

    declared = json.load(open(sys.argv[1]))
    path = os.path.expanduser("~/.config/aha/config.yaml")
    current = {}
    if os.path.exists(path):
        current = yaml.safe_load(open(path)) or {}

    def merge(into, new):
        for key, value in new.items():
            if isinstance(value, dict) and isinstance(into.get(key), dict):
                for field in [k[: -len("_cmd")] for k in value if k.endswith("_cmd")]:
                    into[key].pop(field, None)
                    into[key].pop(field + "_env", None)
                merge(into[key], value)
            else:
                into[key] = value

    merge(current, declared)
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    os.chmod(directory, 0o700)
    fd, tmp = tempfile.mkstemp(dir=directory)
    with os.fdopen(fd, "w") as fh:
        yaml.safe_dump(current, fh, sort_keys=False)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
  '';
  declaredJson = pkgs.writeText "aha-config.json" (builtins.toJSON declared);

in
{
  options.programs.lyric-aha = {
    enable = lib.mkEnableOption "Lyric's aha CLI";

    rev = lib.mkOption {
      type = lib.types.str;
      description = ''
        lyric-tools commit to install. Bumping it is the only way aha changes
        here: `aha system update` and its SessionStart hook are not used.
      '';
    };

  };

  config = lib.mkIf cfg.enable {
    home.packages = [ wrapper ];

    # A subshell, as in configs/mic: a bare `exit` here would end the whole
    # activation run, not just this step. Every failure is soft and leaves the
    # previous install working.
    home.activation.installLyricAha = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
      (
        export PATH="${config.home.path}/bin:/run/current-system/sw/bin:/etc/profiles/per-user/${config.home.username}/bin${lib.optionalString isDarwin ":/opt/homebrew/bin"}:$PATH"
        export UV_PYTHON_DOWNLOADS=never
        # Out of PATH on purpose: the wrapper above is the `aha` people run.
        export UV_TOOL_BIN_DIR="${stateDir}/bin"
        mkdir -p "${stateDir}"

        if [ ! -d "${srcDir}/.git" ] &&
          ! git clone --quiet --filter=blob:none https://github.com/lyric-tech/lyric-tools.git "${srcDir}"; then
          echo "aha: could not clone lyric-tech/lyric-tools; skipping"
          exit 0
        fi
        if [ "$(git -C "${srcDir}" rev-parse HEAD 2>/dev/null)" != "${cfg.rev}" ]; then
          if ! { git -C "${srcDir}" fetch --quiet origin "${cfg.rev}" &&
                 git -C "${srcDir}" checkout --quiet --detach "${cfg.rev}"; }; then
            echo "aha: could not check out ${cfg.rev}; keeping the installed aha"
            exit 0
          fi
        fi

        if [ "$(cat "${stateDir}/installed-rev" 2>/dev/null)" != "${cfg.rev}" ] || [ ! -x "${venvAha}" ]; then
          constraints="$(mktemp)"
          if (cd "${srcDir}" && uv export --frozen --no-hashes --no-emit-workspace --package aha -o "$constraints" >/dev/null) &&
             uv tool install --quiet --force --python "${python}/bin/python3" -c "$constraints" --from "${srcDir}/tools/aha" aha; then
            echo "${cfg.rev}" > "${stateDir}/installed-rev"
            echo "aha: installed lyric-tools ${cfg.rev}"
          else
            echo "aha: install of ${cfg.rev} failed; keeping the previous one"
          fi
          rm -f "$constraints"
        fi

        # A hand-run `uv tool install` leaves ~/.local/bin/aha, which configs/mic
        # puts ahead of the profile on PATH: it would bypass the wrapper.
        stale="${home}/.local/bin/aha"
        if [ -L "$stale" ] && [[ "$(readlink "$stale")" == */uv/tools/aha/* ]]; then
          rm -f "$stale"
        elif [ -f "$stale" ] && grep -q "lyric-aha interim wrapper" "$stale" 2>/dev/null; then
          rm -f "$stale"
        fi

        [ -x "${venvPython}" ] || exit 0
        "${venvPython}" -I ${mergeConfig} ${declaredJson} || echo "aha: could not merge ~/.config/aha/config.yaml"
        ${wrapper}/bin/aha system init --runbooks-only >/dev/null 2>&1 || echo "aha: could not write the runbook portal config"

        # First run only: discovery reads Grafana through pass, so it needs an
        # unlocked GPG agent, and re-running it would churn a working list.
        for p in notprod prod; do
          if ! "${venvPython}" -I -c "import sys, yaml, os; c = yaml.safe_load(open(os.path.expanduser('~/.config/aha/config.yaml'))) or {}; sys.exit(0 if ((c.get('profiles') or {}).get(sys.argv[1]) or {}).get('clusters') else 1)" "$p" 2>/dev/null; then
            ${wrapper}/bin/aha -p "$p" system clusters discover >/dev/null 2>&1 ||
              echo "aha: $p cluster discovery skipped (needs pass unlocked): run 'aha -p $p system clusters discover'"
          fi
        done
      )
    '';
  };
}
