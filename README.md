<div align="center">
  <img src="logo.png" alt="dotfiles logo" width="300">
</div>

# dotfiles

Nix is my way of setting up and managing my computers. It's an entirely declarative way of saying what you want. Some people also say it's a cult.

## How broad it is

- **ninezeroes** — NixOS (x86_64-linux)
- **trueswiftie** — macOS (aarch64-darwin)
- **festie** — standalone home-manager (x86_64-linux), for the agentfest container
- **puffin** — the same for the work computer: festie with none of my keys, which borrows what it needs from festie (`configs/lend`)

## How to navigate

- The `hosts/` directory contains the entrypoints to different architectures of machines.
- The `configs/` directory contains how individual software should be configured.

## Going ahead and using it

```bash
# on a new system, you wouldn't even have the nix CLI
curl -sSf -L https://install.lix.systems/lix | sh -s -- install
```

Apply a configuration:

```bash
# NixOS
sudo nixos-rebuild switch --flake .#ninezeroes

# macOS (name the host: without it, darwin-rebuild looks for the Mac's current name)
sudo nix run nix-darwin/nix-darwin-25.11#darwin-rebuild -- switch --flake .#trueswiftie

# the festie container (no system to rebuild, just activate the home profile)
nix run home-manager/master -- switch --flake .#festie
```

On a new Mac, both VPNs need a sign-in once, in a new terminal after the first switch:

```bash
# Tailscale, for the homelab
tailscale login

# NetBird, for Lyric (needs `gh auth login` first)
gh api 'repos/lyric-tech/lyric-tools/contents/tools/netbird/netbird-setup.sh?ref=main' -H 'Accept: application/vnd.github.raw' > /tmp/netbird-setup.sh
bash /tmp/netbird-setup.sh mac
```

## What else

Sometimes you might have to ask Nix to skip cache, and the flag for that is `--option eval-cache false`.

---

My dotfiles setup has evolved over the years, starting from maybe ... Ansible? I used NixOS (the real thing) for about a year before moving on to application-level Nix on macOS. I think I value convenience over [BTW-ism](https://knowyourmeme.com/memes/btw-i-use-arch).
