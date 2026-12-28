# Tailscale (the homelab) and NetBird (Lyric's VPN) on the same Mac.
#
# Both take their addresses from 100.64.0.0/10. NetBird puts this Mac in
# 100.107.0.0/16 and routes that whole block into its tunnel, so a Tailscale
# machine that lands in it is cut off while NetBird is up: its name still
# resolves, but nothing connects. kanmani (100.107.184.86) is one, and it
# serves every *.taptappers.club site. tailscale-pin-routes, below, keeps
# such machines on Tailscale.
#
# DNS needs no glue. Each VPN registers resolvers for its own domains only:
# Tailscale writes /etc/resolver files (pig-universe.ts.net, ts.net and its
# search domain), and NetBird, while its DNS is on, gives macOS its match
# domains (netbird.selfhosted, svc.cluster.local, notprod-*.lyric.tech).
# Every other name goes to the network's resolver, as before.
#
# NetBird itself: Homebrew installs it (software.nix) and keeps its settings in
# its own files. On a new Mac, Lyric's netbird-setup.sh signs in the first time
# (README); a plain `netbird up` would go to NetBird's public cloud. After that,
# `netbird up` renews the weekly sign-in. Lyric's JumpCloud profile (lyric-tools
# tools/netbird/jumpcloud) pins the settings on Macs that have it. This one had
# it for a day, until 2026-12-22.
{ config, lib, pkgs, user, ... }:
let
  pinRoutes = pkgs.writeShellApplication {
    name = "tailscale-pin-routes";
    runtimeInputs = [ pkgs.jq config.services.tailscale.package ];
    text = ''
      # For each Tailscale peer that the routing table sends somewhere other
      # than Tailscale's interface, add a host route on that interface: the
      # longest prefix wins. Runs at start, on every route change and every
      # five minutes. The routes go away with the interface, so nothing
      # outlives a reboot or a Tailscale restart.
      state=/var/run/tailscale-pin-routes # the addresses pinned so far
      netbird=/opt/homebrew/bin/netbird

      say() { printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"; }

      pin() {
        local ts_json self ts_if peers taken="" ip via kept=""

        ts_json=$(tailscale status --json 2>/dev/null) || return 0
        self=$(jq -r '[.Self.TailscaleIPs[]? | select(test("^[0-9.]+$"))][0] // empty' <<<"$ts_json")
        [ -n "$self" ] || return 0
        ts_if=$(/sbin/ifconfig | awk -v ip="$self" '
          /^[^ \t]/ { iface = $1; sub(/:$/, "", iface) }
          $1 == "inet" && $2 == ip { print iface; exit }')
        [ -n "$ts_if" ] || return 0
        peers=$(jq -r '.Peer[]? | .TailscaleIPs[]? | select(test("^[0-9.]+$"))' <<<"$ts_json" | sort -u)

        # Addresses NetBird uses itself (this Mac's and its peers'). Pinning
        # one of those would cut off that NetBird machine instead.
        if [ -x "$netbird" ]; then
          taken=$("$netbird" status --json 2>/dev/null |
            jq -r '(.netbirdIp, .peers.details[]?.netbirdIp) // empty | sub("/.*"; "")' 2>/dev/null || true)
        fi

        for ip in $peers; do
          via=$(/sbin/route -n get "$ip" 2>/dev/null | awk '$1 == "interface:" { print $2 }' || true)
          [ "$via" = "$ts_if" ] && continue
          if grep -qxF -- "$ip" <<<"$taken"; then
            say "left $ip alone: NetBird uses that address too"
            continue
          fi
          if /sbin/route -n add -host "$ip" -interface "$ts_if" >/dev/null 2>&1 ||
            /sbin/route -n change -host "$ip" -interface "$ts_if" >/dev/null 2>&1; then
            say "pinned $ip to $ts_if (it was going to ''${via:-nowhere})"
            grep -qxF -- "$ip" "$state" 2>/dev/null || echo "$ip" >>"$state"
          else
            say "could not pin $ip to $ts_if"
          fi
        done

        # Unpin addresses that are no longer Tailscale peers.
        [ -s "$state" ] || return 0
        while IFS= read -r ip; do
          if grep -qxF -- "$ip" <<<"$peers"; then
            kept+="$ip"$'\n'
          else
            /sbin/route -n delete -host "$ip" -interface "$ts_if" >/dev/null 2>&1 || true
            say "unpinned $ip: no longer a Tailscale peer"
          fi
        done <"$state"
        printf '%s' "$kept" >"$state"
      }

      say "watching routes"
      pin
      while :; do
        rc=0
        IFS= read -r -t 300 line || rc=$?
        if [ "$rc" -eq 0 ]; then
          case $line in
            # ARP entries and per-destination clones come and go all the time.
            *LLINFO* | *WASCLONED*) continue ;;
            RTM_ADD:* | RTM_DELETE:* | RTM_CHANGE:* | RTM_NEWADDR:* | RTM_DELADDR:* | RTM_IFINFO:*) ;;
            *) continue ;;
          esac
          # A VPN coming up sends dozens of messages. Let them settle, for up
          # to three seconds, then look once.
          end=$((SECONDS + 3))
          while [ "$SECONDS" -lt "$end" ] && IFS= read -r -t 0.5 _; do :; done
        elif [ "$rc" -le 128 ]; then
          exit 1 # route monitor stopped; launchd starts this again
        fi # else five quiet minutes: look anyway, for new Tailscale peers
        pin
      done < <(/sbin/route -n monitor)
    '';
  };
in
{
  services.tailscale.enable = true;

  # nix-darwin's Tailscale module links /etc/resolver/ts.net into /etc/static.
  # tailscaled writes that file itself, refuses to follow the link, and
  # reports "failed to set the DNS configuration: openat ts.net: path escapes
  # from parent". Without the link it writes its own, and removes it again
  # when it stops.
  environment.etc."resolver/ts.net".enable = lib.mkForce false;

  launchd.daemons.tailscale-pin-routes = {
    command = lib.getExe pinRoutes;
    serviceConfig = {
      KeepAlive = true;
      RunAtLoad = true;
      ThrottleInterval = 30;
      StandardOutPath = "/var/log/tailscale-pin-routes.log";
      StandardErrorPath = "/var/log/tailscale-pin-routes.log";
    };
  };

  # NetBird's DNS is on by default, but on 2026-12-21 it was found switched off,
  # and no Lyric name resolved. `netbird up` takes this from the environment, so
  # it turns DNS back on whenever it connects. While NetBird is connected
  # nothing changes: run `netbird down` first. This also beats a --disable-dns
  # flag, so change it here.
  home-manager.users.${user.username}.home.sessionVariables.NB_DISABLE_DNS = "false";

  # tailscaled writes its /etc/resolver files only while its DNS setting is
  # on, so pin that one setting. `tailscale set` changes only what it is
  # given, and fails harmlessly while tailscaled is down or signed out.
  system.activationScripts.postActivation.text = lib.mkAfter ''
    ${lib.getExe' config.services.tailscale.package "tailscale"} set --accept-dns=true >/dev/null 2>&1 || true
  '';
}
