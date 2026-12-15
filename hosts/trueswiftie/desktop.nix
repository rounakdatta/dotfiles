# What the Dock and the menu bar show on trueswiftie. The switch writes all
# of it, so none of it is set by hand in System Settings.
{ config, lib, pkgs, ... }:
let
  user = config.system.primaryUser;

  # The third-party apps in the menu bar. launchd opens them at login, so
  # this list, not each app's own "open at login" toggle, decides what runs.
  menuBarApps = [ "BetterDisplay" "Nextcloud" "Netfluss" ];

  # Apps that keep running but stay out of the menu bar. macOS 26 stores each
  # "Allow in the Menu Bar" switch in the app's own preferences, keyed by its
  # status item's name: Item-0 unless the app names it. A running app may not
  # notice a change until it restarts.
  hiddenFromMenuBar = {
    # Slack names its icon with the UUID it keeps, base64-encoded, in
    # ~/Library/Application Support/Slack/tray_uuid_v1 (created on first run).
    "com.tinyspeck.slackmacgap" = "c348f22c-d9d9-40d4-8685-b8a77bdd90f3";
    "com.jumpcloud.jcagent-tray" = "Item-0"; # JumpCloud, Lyric's MDM agent
    "com.google.Chrome" = "Item-0"; # shown while background apps run
  };

  # Login items whose app no longer exists, such as Hammerspoon's once
  # Homebrew has removed the app.
  pruneLoginItems = pkgs.writeText "prune-login-items.applescript" ''
    with timeout of 30 seconds
      tell application "System Events"
        set stale to {}
        repeat with li in (get every login item)
          if not (exists disk item ((path of li) as text)) then set end of stale to name of li
        end repeat
        repeat with n in stale
          delete login item (n as text)
        end repeat
      end tell
    end timeout
  '';
in
{
  system.defaults.dock = {
    persistent-apps = map (app: { inherit app; }) [
      "/Applications/Firefox.app"
      "/Applications/Google Chrome.app"
      "/Applications/Nix Apps/kitty.app"
      "/Applications/Obsidian.app"
      "/Applications/Slack.app"
      "/Applications/Paseo.app"
      "/System/Applications/System Settings.app"
    ];
    persistent-others = [{
      folder = {
        path = "/Users/${user}/Downloads";
        arrangement = "date-added";
        displayas = "stack";
        showas = "fan";
      };
    }];
    show-recents = false;
    wvous-br-corner = 1; # no hot corner; macOS puts Quick Note here
  };

  # The rest of the menu bar: input menu, Wi-Fi, battery, Spotlight, Control
  # Center and the clock. Anything not listed keeps its macOS default.
  system.defaults.menuExtraClock = {
    ShowDayOfWeek = true;
    ShowDate = 0; # when space allows
    ShowAMPM = true;
    Show24Hour = false;
    ShowSeconds = false;
  };

  system.defaults.CustomUserPreferences = lib.mapAttrs
    (_: item: { "NSStatusItem VisibleCC ${item}" = false; })
    hiddenFromMenuBar // {
    # macOS 26 reads menu bar visibility from these keys. nix-darwin's
    # controlcenter options write the older ByHost keys, which it ignores.
    "com.apple.controlcenter" = {
      "NSStatusItem VisibleCC WiFi" = true;
      "NSStatusItem VisibleCC Battery" = true;
      "NSStatusItem VisibleCC Clock" = true;
      "NSStatusItem VisibleCC BentoBox-0" = true; # Control Center itself
    };
    "com.apple.TextInputMenu".visible = true;

    # Netfluss shows upload over download in the menu bar's own text colour,
    # with no other indicators. It shows a welcome window only while its
    # settings are empty, so writing these before its first launch skips it.
    "com.local.netfluss" = {
      menuBarMode = "rates";
      menuBarUploadTextColor = "system";
      menuBarDownloadTextColor = "system";
      menuBarDecimals = 10; # whole numbers; 0 means "Auto" (up to two decimals)
      menuBarVPNIndicator = "off";
      menuBarShowCountryFlag = false;
      menuBarLinkIndicator = false;
      menuBarShowResolver = false;
    };
  };

  launchd.user.agents = lib.listToAttrs (map
    (app: lib.nameValuePair (lib.toLower app) {
      serviceConfig = {
        ProgramArguments = [ "/usr/bin/open" "-g" "-a" "/Applications/${app}.app" ];
        RunAtLoad = true;
      };
    })
    menuBarApps);

  # After Homebrew, which runs earlier in activation, has removed any apps.
  # The first run asks once whether the terminal may control System Events.
  # Until that is allowed, or if it times out, this step does nothing.
  system.activationScripts.postActivation.text = lib.mkAfter ''
    launchctl asuser "$(id -u ${user})" sudo -u ${user} /usr/bin/osascript ${pruneLoginItems} >/dev/null 2>&1 || true
  '';
}
