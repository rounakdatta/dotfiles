{ config, lib, pkgs, ... }:

let
  cfg = config.programs.claude-skills;
  localSkills = ./skills;
in
{
  options.programs.claude-skills = {
    enable = lib.mkOption { type = lib.types.bool; default = true; };

    enablePrivate = lib.mkEnableOption "private skills";

    privateRepo = {
      url = lib.mkOption { type = lib.types.str; default = ""; };
      ref = lib.mkOption { type = lib.types.str; default = "main"; };
    };
  };

  config = lib.mkIf cfg.enable {
    # Local skills from dotfiles (nix-managed)
    home.file.".claude/skills" = {
      source = localSkills;
      recursive = true;
    };

    # Sync private repo and link skills based on per-skill metadata.
    home.activation.syncPrivateSkills = lib.mkIf cfg.enablePrivate (
      lib.hm.dag.entryAfter [ "writeBoundary" ] ''
        # `git`, and the `ssh` it runs, from the profile. The activation's own
        # PATH is a fixed list without either, so a bare `git` here died with
        # "command not found" on every boot and took the rest of the
        # activation with it. `ssh` is in /usr/bin on darwin.
        export PATH="${config.home.path}/bin:/run/current-system/sw/bin:/etc/profiles/per-user/${config.home.username}/bin:$PATH:/usr/bin"

        SKILLS_DIR="$HOME/.claude/skills"
        CACHE_DIR="$HOME/.cache/agent-smith"
        EXTERNAL_CACHE_DIR="$HOME/.cache/agent-smith-externals"
        GENERATED_SKILLS_DIR="$HOME/.cache/agent-smith-generated-skills"
        MANAGED_LINKS_FILE="$HOME/.cache/agent-smith-managed-links"
        JQ_BIN="${pkgs.jq}/bin/jq"

        mkdir -p "$SKILLS_DIR"
        mkdir -p "$EXTERNAL_CACHE_DIR"
        mkdir -p "$GENERATED_SKILLS_DIR"
        mkdir -p "$(dirname "$MANAGED_LINKS_FILE")"

        expand_path() {
          case "$1" in
            "~")
              printf '%s\n' "$HOME"
              ;;
            "~/"*)
              printf '%s/%s\n' "$HOME" "''${1#"~/"}"
              ;;
            *)
              printf '%s\n' "$1"
              ;;
          esac
        }

        root_skill_destination() {
          root="$(expand_path "$1")"
          root="''${root%/}"
          printf '%s/.claude/skills\n' "$root"
        }

        # A branch as its remote has it now, asked for once a run: many skills
        # come from the same one. What fails (no network yet at boot, not
        # signed in to GitHub yet, a lock that a killed git left) keeps what is
        # here and says so, instead of ending every activation step after this
        # one. False: there is nothing here at all.
        asked=" "
        up_to_date() { # folder, address, branch
          case "$asked" in
            *" $1@$3 "*) ;;
            *)
              asked="$asked$1@$3 "
              if [ -d "$1/.git" ]; then git -C "$1" fetch origin "$3"; else git clone -b "$3" "$2" "$1"; fi \
                || echo "note: $2 can't be read now" >&2
              ;;
          esac
          [ -d "$1/.git" ] || return 1
          { git -C "$1" checkout -q -f -B "$3" "origin/$3" && git -C "$1" clean -qfd; } || echo "note: $1 stays as it is" >&2
        }

        up_to_date "$CACHE_DIR" ${cfg.privateRepo.url} ${cfg.privateRepo.ref} || true

        # Remove only previously managed links.
        if [ -f "$MANAGED_LINKS_FILE" ]; then
          while IFS= read -r old_link; do
            [ -L "$old_link" ] && rm -f "$old_link"
          done < "$MANAGED_LINKS_FILE"
        fi
        : > "$MANAGED_LINKS_FILE"

        # A skill is any directory containing skill.json or SKILL.md.
        while IFS= read -r skill_dir; do
          manifest="$skill_dir/skill.json"
          skill_name="$(basename "$skill_dir")"
          resolved_skill_dir="$skill_dir"

          enabled="true"
          destinations="$SKILLS_DIR"
          source=""
          links=""

          # Optional skill metadata:
          # {
          #   "enabled": true,
          #   "global": false,
          #   "roots": ["~/work/byoc"],
          #   "source": "https://github.com/owner/repo/tree/main/path/to/skill",
          #   "links": { "~/.claude/skill-assets/<skill>": "scripts" }
          # }
          #
          # Legacy "destinations" is still supported for exact install paths.
          if [ -f "$manifest" ]; then
            enabled="$("$JQ_BIN" -r '.enabled // true' "$manifest" 2>/dev/null || echo true)"
            if [ "$enabled" != "true" ]; then
              continue
            fi

            if "$JQ_BIN" -e 'has("destinations")' "$manifest" >/dev/null 2>&1; then
              destinations="$("$JQ_BIN" -r '(.destinations // [])[]' "$manifest" 2>/dev/null || true)"
            else
              destinations=""

              if "$JQ_BIN" -e '.global == true' "$manifest" >/dev/null 2>&1; then
                destinations="$SKILLS_DIR"
              fi

              roots="$("$JQ_BIN" -r '
                def as_list:
                  if type == "array" then .[]
                  elif type == "string" then .
                  else empty
                  end;
                (.roots // .projectRoots // .root // []) | as_list
              ' "$manifest" 2>/dev/null || true)"

              if [ -n "$roots" ]; then
                root_destinations="$(printf '%s\n' "$roots" | while IFS= read -r root; do
                  [ -n "$root" ] || continue
                  root_skill_destination "$root"
                done)"
                if [ -n "$root_destinations" ]; then
                  if [ -n "$destinations" ]; then
                    destinations="$(printf '%s\n%s' "$destinations" "$root_destinations")"
                  else
                    destinations="$root_destinations"
                  fi
                fi
              fi

              if [ -z "$destinations" ]; then
                echo "No global or roots configured for $skill_name; defaulting to user skills"
                destinations="$SKILLS_DIR"
              fi
            fi

            source="$("$JQ_BIN" -r '.source // empty' "$manifest" 2>/dev/null || true)"
            links="$("$JQ_BIN" -r '(.links // {}) | to_entries[] | "\(.key)\t\(.value)"' "$manifest" 2>/dev/null || true)"
          fi

          if [ -n "$source" ]; then
            case "$source" in
              https://github.com/*/tree/*)
                repo_path="''${source#https://github.com/}"
                repo_path="''${repo_path%%/tree/*}"
                ref_and_subpath="''${source#https://github.com/$repo_path/tree/}"
                ref="''${ref_and_subpath%%/*}"
                subpath="''${ref_and_subpath#"$ref"/}"
                repo_url="https://github.com/''${repo_path}.git"
                repo_cache_dir="$EXTERNAL_CACHE_DIR/$(printf '%s' "''${repo_path}" | tr '/' '_')"

                if ! up_to_date "$repo_cache_dir" "$repo_url" "$ref"; then
                  echo "note: skipping $skill_name: it comes from $repo_path" >&2
                  continue
                fi

                resolved_skill_dir="$repo_cache_dir/''${subpath}"
                ;;
              *)
                echo "Unsupported skill source for $skill_name: $source"
                continue
                ;;
            esac
          fi

          if [ ! -f "$resolved_skill_dir/SKILL.md" ]; then
            echo "Skipping $skill_name because SKILL.md is missing at $resolved_skill_dir"
            continue
          fi

          if [ -n "$source" ]; then
            generated_skill_dir="$GENERATED_SKILLS_DIR/$skill_name"
            rm -rf "$generated_skill_dir"
            mkdir -p "$generated_skill_dir"
            cp -R "$resolved_skill_dir"/. "$generated_skill_dir"/

            skill_md="$generated_skill_dir/SKILL.md"
            rewritten_skill_md="$generated_skill_dir/SKILL.md.tmp"
            awk -v skill_name="$skill_name" '
              NR == 1 && $0 == "---" { in_frontmatter = 1; print; next }
              in_frontmatter && $1 == "name:" && !rewritten {
                print "name: " skill_name
                rewritten = 1
                next
              }
              in_frontmatter && $0 == "---" {
                if (!rewritten) {
                  print "name: " skill_name
                  rewritten = 1
                }
                print
                in_frontmatter = 0
                next
              }
              { print }
            ' "$skill_md" > "$rewritten_skill_md"
            mv "$rewritten_skill_md" "$skill_md"

            resolved_skill_dir="$generated_skill_dir"
          fi

          printf '%s\n' "$destinations" | while IFS= read -r destination; do
            [ -n "$destination" ] || continue

            destination="$(expand_path "$destination")"

            mkdir -p "$destination"
            target="$destination/$skill_name"
            ln -sfn "$resolved_skill_dir" "$target"
            echo "$target" >> "$MANAGED_LINKS_FILE"
          done

          # Extra links into the skill's own directory. The aha skills
          # (lyric-tech/claude-plugins-devops) call their scripts at a fixed
          # ~/.claude/skill-assets/<skill>/ path that only aha's own installer
          # used to create. A real file or directory there is never replaced:
          # `ln -sfn` onto a directory would nest the link inside it instead.
          printf '%s\n' "$links" | while IFS="$(printf '\t')" read -r link_path link_rel; do
            [ -n "$link_path" ] || continue
            link_path="$(expand_path "$link_path")"
            if [ -e "$link_path" ] && [ ! -L "$link_path" ]; then
              echo "Not linking $link_path for $skill_name: a real file or directory is there"
              continue
            fi
            mkdir -p "$(dirname "$link_path")"
            ln -sfn "$resolved_skill_dir/$link_rel" "$link_path"
            echo "$link_path" >> "$MANAGED_LINKS_FILE"
          done
        done < <(
          if [ -d "$CACHE_DIR" ]; then
            find "$CACHE_DIR" \( -type f -name 'skill.json' -o -type f -name 'SKILL.md' \) -print0 | xargs -0 -I{} dirname "{}" | sort -u
          fi
        )
      ''
    );

    # Sync HOW_TO_*.MD files into destination/CLAUDE.md using frontmatter metadata.
    # Supported metadata:
    # ---
    # enabled: true
    # destinations:
    #   - "~/work/byoc"
    # ---
    home.activation.syncClaudeDocs = lib.mkIf cfg.enablePrivate (
      lib.hm.dag.entryAfter [ "syncPrivateSkills" ] ''
        CACHE_DIR="$HOME/.cache/agent-smith"

        find "$CACHE_DIR" -maxdepth 1 -type f \( -name 'HOW_TO_*.MD' -o -name 'HOW_TO_*.md' \) | sort | while IFS= read -r doc; do
          enabled="true"
          destinations=""

          if [ "$(head -n 1 "$doc")" = "---" ]; then
            frontmatter="$(awk 'NR == 1 && $0 == "---" {in_frontmatter=1; next} in_frontmatter && $0 == "---" {exit} in_frontmatter {print}' "$doc")"
            enabled="$(printf '%s\n' "$frontmatter" | awk -F': *' '$1 == "enabled" {print $2; found=1} END {if (!found) print "true"}')"
            destinations="$(printf '%s\n' "$frontmatter" | awk '/^[[:space:]]*-[[:space:]]*/ {sub(/^[[:space:]]*-[[:space:]]*/, "", $0); gsub(/^"|"$/, "", $0); print}')"
          fi

          if [ "$enabled" != "true" ]; then
            continue
          fi

          body_file="$(mktemp)"
          if [ "$(head -n 1 "$doc")" = "---" ]; then
            awk 'NR == 1 && $0 == "---" {in_frontmatter=1; next} in_frontmatter && $0 == "---" {in_frontmatter=0; next} !in_frontmatter {print}' "$doc" > "$body_file"
          else
            cat "$doc" > "$body_file"
          fi

          while IFS= read -r destination; do
            [ -n "$destination" ] || continue

            case "$destination" in
              "~")
                destination="$HOME"
                ;;
              "~/"*)
                destination="$HOME/''${destination#"~/"}"
                ;;
            esac

            if [ ! -d "$destination" ]; then
              continue
            fi

            cp "$body_file" "$destination/CLAUDE.md"

            # Codex, OpenCode and Antigravity read AGENTS.md and never
            # CLAUDE.md: the same instructions, under their name. A real
            # AGENTS.md already there is not this one's to replace.
            if [ ! -e "$destination/AGENTS.md" ] || [ -L "$destination/AGENTS.md" ]; then
              ln -sfn CLAUDE.md "$destination/AGENTS.md"
            fi
          done <<EOF
        $destinations
        EOF

          rm -f "$body_file"
        done
      ''
    );
  };
}
