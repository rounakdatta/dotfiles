# Apps that only come as a DMG; the list is in software.nix. Each one becomes a
# Nix package: the image is downloaded by hash, unpacked without mounting it,
# and its app checked against the developer's signature. nix-darwin then copies
# the app to /Applications/Nix Apps, and removes it once its entry is gone.
#
# Prefer a cask if Homebrew has one, because those update themselves. An app
# from here stays on the version its hash names: the copy belongs to root, and
# a switch undoes whatever an updater did to it. To update, change url and hash.
{ config, lib, pkgs, ... }:
let
  cfg = config.programs.dmg-apps;

  mkApp = name: { url, hash, teamId }:
    let
      pname = lib.strings.sanitizeDerivationName (lib.toLower name);

      # Signed with a Developer ID certificate from Apple, and this developer's.
      requirement = lib.concatStringsSep " and " [
        "anchor apple generic"
        "certificate 1[field.1.2.840.113635.100.6.2.6] exists"
        "certificate leaf[field.1.2.840.113635.100.6.1.13] exists"
        "certificate leaf[subject.OU] = \"${toString teamId}\""
      ];
    in
    pkgs.stdenvNoCC.mkDerivation {
      name = "${pname}-dmg-app";

      src = pkgs.fetchurl {
        inherit url hash;
        # Nix takes a download it already has if the name and hash match, so a
        # new url with the old hash would quietly keep the old version. With
        # the url in the name, it downloads again and reports the mismatch.
        name = "${pname}-${lib.substring 0 8 (builtins.hashString "sha256" url)}.dmg";
      };

      # Reads HFS+ and APFS images, in every compression macOS writes.
      nativeBuildInputs = [ pkgs._7zz ];
      sourceRoot = ".";

      # The signature covers every file in the app, so change none of them.
      dontPatch = true;
      dontConfigure = true;
      dontBuild = true;
      dontFixup = true;

      env = {
        inherit url;
        bundle = "${name}.app";
      };
      installPhase = ''
        runHook preInstall

        found=()
        while IFS= read -r -d "" app; do
          if [ "''${app##*/}" = "$bundle" ]; then found+=("$app"); fi
        done < <(find . -name '*.app' -type d -prune -print0)
        if [ "''${#found[@]}" -ne 1 ]; then
          echo "dmg-apps: expected one $bundle in $url, found ''${#found[@]}. The image holds:" >&2
          find . -mindepth 1 -maxdepth 2 ! -name env-vars -printf '  %P\n' | sort >&2
          exit 1
        fi
        mkdir -p "$out/Applications"
        mv "''${found[0]}" "$out/Applications/"

        # Keep the image for as long as the app is installed. Every nixpkgs
        # update rebuilds this package, and by then the garbage collector would
        # have taken the image and the vendor may have replaced it.
        mkdir "$out/nix-support"
        echo "$src" > "$out/nix-support/dmg"

        runHook postInstall
      '';

      # Gatekeeper only stops quarantined files, which Nix's downloads never
      # are, so check here that the developer signed the app and nobody has
      # changed it since. A build can run the system's codesign because Nix has
      # no sandbox on macOS unless asked.
      doInstallCheck = teamId != null;
      installCheckPhase = ''
        runHook preInstallCheck

        app="$out/Applications/$bundle"
        if ! /usr/bin/codesign --verify --deep --strict \
          --test-requirement=${lib.escapeShellArg "=${requirement}"} "$app"; then
          echo "dmg-apps: $bundle was changed, or team ${toString teamId} did not sign it. Its signature:" >&2
          /usr/bin/codesign -dvv "$app" 2>&1 | grep -E '^(Authority|TeamIdentifier|Signature)=' >&2 || true
          # Some apps, such as VLC, also sign files that are not code. Those
          # signatures are kept in extended attributes.
          if 7zz l -sns "$src" | grep ':com\.apple\.cs\.' > /dev/null; then
            echo "Part of it is in extended attributes, which Nix does not keep, so this app needs a cask." >&2
          fi
          exit 1
        fi

        runHook postInstallCheck
      '';

      meta = {
        platforms = lib.platforms.darwin;
        sourceProvenance = [ lib.sourceTypes.binaryNativeCode ];
      };
    };
in
{
  options.programs.dmg-apps = lib.mkOption {
    default = { };
    description = "Apps to install from DMGs, by the name of the app in the image, without .app.";
    example = lib.literalExpression ''
      {
        "BetterDisplay" = {
          url = "https://github.com/waydabber/BetterDisplay/releases/download/v5.4.2/BetterDisplay-v5.4.2.dmg";
          hash = "sha256-sliTFaLTh1HsJsaM3B/+yRnJ/Q49xP9e5d4Y81lNNLo=";
          teamId = "299YSU96J7";
        };
      }
    '';
    type = lib.types.attrsOf (lib.types.submodule {
      options = {
        url = lib.mkOption {
          type = lib.types.str;
          description = "Where the DMG is. Prefer an address that names the version.";
        };
        hash = lib.mkOption {
          type = lib.types.str;
          description = "The DMG's hash. Leave it empty and the build prints it.";
        };
        teamId = lib.mkOption {
          type = lib.types.nullOr (lib.types.strMatching "[A-Z0-9]{10}");
          description = ''
            The Apple Team ID of the developer, from `codesign -dv` on a copy you
            trust. If it is wrong, the build prints who did sign the app. null
            skips the check, for apps that have no Developer ID signature.
          '';
        };
      };
    });
  };

  config = {
    environment.systemPackages = lib.mapAttrsToList mkApp cfg;

    # Two copies of an app fight over its settings, permissions and login item.
    # Homebrew derives a cask's name from the app's in this way.
    assertions = lib.mapAttrsToList
      (name: _: {
        assertion = !lib.elem
          (lib.toLower (lib.replaceStrings [ " " ] [ "-" ] name))
          (map (cask: baseNameOf cask.name) config.homebrew.casks);
        message = "${name} is in both homebrew.casks and programs.dmg-apps. Remove one.";
      })
      cfg;
  };
}
