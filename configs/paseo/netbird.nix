{ config, lib, pkgs, ... }:

# The daemon over NetBird, the VPN, instead of Paseo's relay: the phone
# connects straight to this Mac's NetBird address. Whoever reaches Paseo's port
# runs commands as this user, so that address opens only behind a password, and
# pf drops the port everywhere but on this Mac and NetBird (the host's
# configuration.nix, as that half needs root).
#
# The address and the password are looked up at every start and switch, not
# declared. NetBird picks the address when a Mac signs in, and a Mac that signs
# in afresh gets another. The password is in pass, at Account/<NetBird name>;
# config.json gets its bcrypt hash once, so one changed later from the app or
# with `paseo daemon set-password` survives a switch.
#
# Try it from the phone, not from here: macOS sends a Mac's own NetBird address
# into the tunnel, so on this Mac it times out even when everything works.
let
  cfg = config.programs.paseo;

  listen = pkgs.writeShellApplication {
    name = "paseo-netbird-listen";
    runtimeInputs = [ pkgs.coreutils pkgs.jq pkgs.mkpasswd ];
    text = ''
      # Writes config.json only; `paseo reload` applies it, the password
      # included, without a restart. netbird and pass come from the PATH.
      config="''${PASEO_HOME:-$HOME/.paseo}/config.json"

      netbird_status() { netbird status --json 2>/dev/null | jq -r "$1 // empty" 2>/dev/null || true; }
      name="$(netbird_status .fqdn)"
      address="$(netbird_status '.netbirdIp | capture("^(?<ip>[0-9.]+)/") | .ip')"

      hash="$(jq -r '.daemon.auth.password // empty' "$config")"
      if [ -z "$hash" ] && [ -n "$name" ]; then
        password="$(pass show "Account/$name" | head -n1 || true)"
        [ -z "$password" ] || hash="$(mkpasswd -m bcrypt -R 12 -s <<<"$password")"
      fi

      if [ -z "$hash" ]; then
        echo "paseo-netbird-listen: no password in pass at Account/''${name:-<NetBird name>}, so Paseo answers this Mac only. Once it is there: paseo-daemon apply" >&2
        listen="127.0.0.1:6767"
      elif [ -n "$address" ]; then
        listen="127.0.0.1:6767,$address:6767"
      else
        # NetBird is down: the last address stays, and Paseo keeps trying it.
        exit 0
      fi

      umask 077
      jq --arg listen "$listen" --arg hash "$hash" '
        .daemon.listen = $listen
        | if $hash == "" then . else .daemon.auth.password = $hash end
      ' "$config" > "$config.tmp"
      mv "$config.tmp" "$config"
    '';
  };
in
{
  options.programs.paseo.netbird.enable = lib.mkEnableOption ''
    reaching the launchd-run daemon over NetBird, behind a password, with
    Paseo's relay off'';

  config = lib.mkIf (cfg.enable && cfg.netbird.enable) {
    assertions = [
      {
        assertion = cfg.service.enable;
        message = "programs.paseo.netbird is applied by the daemon's launcher: it needs programs.paseo.service.enable.";
      }
    ];

    home.packages = [ listen ];

    programs.paseo.settings.daemon = {
      relay.enabled = false;
      # Names clients may use for this Mac, besides localhost and its addresses.
      hostnames = [ ".netbird.selfhosted" ];
      # The hosted web app's origin, out; the desktop and phone apps need none.
      cors.allowedOrigins = [ ];
    };
  };
}
