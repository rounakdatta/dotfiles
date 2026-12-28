# What the Dock and the menu bar show on trueswiftie. The switch writes all
# of it except which menu bar icons are allowed; see the note further down.
{ config, lib, pkgs, ... }:
let
  user = config.system.primaryUser;

  # The third-party apps in the menu bar. launchd opens them at login, so
  # this list, not each app's own "open at login" toggle, decides what runs.
  menuBarApps = [ "BetterDisplay" "Nextcloud" "Netfluss" ];
  appPath = app:
    if builtins.hasAttr app config.programs.dmg-apps
    then "/Applications/Nix Apps/${app}.app"
    else "/Applications/${app}.app";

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
  # Center and the clock.
  #
  # Which icons may appear is not declared. macOS 26 keeps that list in
  # Control Center's protected group container (System Settings > Menu Bar).
  # The "NSStatusItem VisibleCC" keys in preferences are copies, which the
  # owning app rewrites when it starts. Switched off there by hand: Slack,
  # JumpCloud.
  system.defaults.menuExtraClock = {
    ShowDayOfWeek = true;
    ShowDate = 0; # when space allows
    ShowAMPM = true;
    Show24Hour = false;
    ShowSeconds = false;
  };

  system.defaults.CustomUserPreferences = {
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
        ProgramArguments = [ "/usr/bin/open" "-g" "-a" (appPath app) ];
        RunAtLoad = true;
      };
    })
    menuBarApps);

  # After Homebrew, which runs earlier in activation. It quits an app to
  # upgrade it, and the agents above only open apps at login, so open any that
  # are closed. Otherwise a switch that upgrades Nextcloud would leave nothing
  # syncing until the next login.
  #
  # Homebrew may also have removed apps, so prune their login items. The first
  # run asks once whether the terminal may control System Events. Until that is
  # allowed, or if it times out, that step does nothing.
  system.activationScripts.postActivation.text = lib.mkAfter ''
    ${lib.concatMapStrings (app: ''
      /usr/bin/pgrep -qif "^${appPath app}/Contents/MacOS/" ||
        launchctl kickstart "gui/$(id -u ${user})/org.nixos.${lib.toLower app}" || true
    '') menuBarApps}
    launchctl asuser "$(id -u ${user})" sudo -u ${user} /usr/bin/osascript ${pruneLoginItems} >/dev/null 2>&1 || true
  '';
}
