# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Personal NixOS dotfiles for a single machine: host `notoast`, user `hagen`, repo checked out at
`~/H4.files`. There is no application code, no test suite, and no build system beyond Nix.
"Building" means rebuilding the system or the home environment.

## Commands

```bash
# Apply changes (nh reads NH_OS_FLAKE / NH_HOME_FLAKE, set in home.nix sessionVariables)
nh os switch -u                  # system generation
nh home switch -u                # home-manager generation

# Evaluate/build without activating — use these to check a change compiles
nix build ./nix/desktop/system#nixosConfigurations.notoast.config.system.build.toplevel
nix build ./nix/desktop/home-manager#homeConfigurations.hagen.activationPackage

nixfmt <file>.nix                # formatting convention for all Nix files
pre-commit run --all-files       # gitleaks secret scan (only configured hook)
git submodule update --init      # scripts/external/niri_tweaks
```

`flake.lock` files are committed (the ignore rule in `.gitignore` is commented out); `-u` on the
`nh` commands bumps them.

`~/scripts/update.sh` (also run at login from `startup.kdl`) re-execs itself in a ghostty window and
runs `nh os switch -u` + `flatpak update`; it spawns `update2.sh` in a second window, which runs
`nh home switch -u` and `nix profile upgrade --all`.

## Architecture

Two independent flakes, both pinning `nixos-26.05` and additionally importing `nixos-unstable` as an
`unstable` arg passed through `specialArgs` / `extraSpecialArgs`. Packages are pulled from `unstable`
selectively by appending a second list to `environment.systemPackages` / `home.packages`.

- `nix/desktop/system/` — `nixosConfigurations.notoast`. `configuration.nix` is just an import list of
  numbered modules: `1-config` (users, nix settings, portals), `2-boot`, `3-amd`, `4-devices`,
  `5-network`, `6-locale`, `7-packages` (system packages **and** all `services`/`programs`/
  `virtualisation` blocks — this is the largest and most-edited module), `8-ai` (ollama-rocm), plus
  the `maccel` flake module. `3-nvidia.nix` is a leftover from a previous GPU and is **not imported**.
  The flake also applies the `nix-cachyos-kernel` overlay, but `2-boot` currently uses
  `unstable.linuxPackages` (the cachyos kernel line is commented out).
  `/etc/nixos` is a symlink to this directory (`NH_OS_FLAKE=/etc/nixos`).
- `nix/desktop/home-manager/` — `homeConfigurations."hagen"`. `~/.config/home-manager` is a symlink to
  this directory, so `nh home switch` evaluates the repo in place.

### GPU: AMD + ROCm

The GPU is an AMD Radeon RX 9070 (RDNA4, `gfx1201`). `3-amd.nix` sets
`nixpkgs.config.rocmSupport = true` globally, so packages with a `rocmSupport` flag (e.g. `blender`)
are built with HIP — and usually built locally, since cache.nixos.org doesn't carry those variants.
It also links a combined ROCm env to `/opt/rocm` for tools that hardcode that path. ROCm ships its own
LLVM (currently 22), which clashes with anything else that loads a different `libclang-cpp`/`libLLVM`
into the same process; `blender` in `7-packages.nix` is wrapped with `LD_PRELOAD` of ROCm's
`libLLVM` for exactly this reason (otherwise Cycles HIP segfaults on first render). If the ROCm LLVM
version changes, the wrapper follows it automatically.

### How config/ reaches the live system (the important part)

`home.nix` defines `dots = builtins.toPath ../../..` (the repo root) and wires directories in via
`home.file`. There are **three different propagation paths**, and knowing which one applies decides
whether an edit needs a rebuild:

1. **Copied into the Nix store** — `icons/`, `themes/`, `scripts/`, `config/ghostty`, `config/hypr`,
   `config/waybar`, `config/niri/config.kdl`, `config/niri/tilemod_config.toml`.
   Edits here are inert until `nh home switch`. `~/scripts` is a store symlink, not the repo.
2. **Live symlink outside home-manager** — `~/.config/noctalia` → `config/noctalia/`. Edits take effect
   immediately, and the running shell writes back to these files (`settings.json`, `colors.json`
   routinely show up dirty in `git status`).
3. **Live via `include` indirection** — home-manager only manages `config/niri/config.kdl`, whose sole
   line is `include "~/H4.files/config/niri/loader.kdl"`. `loader.kdl` then includes `startup.kdl`,
   `binds.kdl`, `input.kdl`, `outputs.kdl`, `design.kdl`, `windows.kdl`, `misc.kdl` straight from the
   repo. Editing any of those is picked up by niri's hot reload with no rebuild. Adding a new `.kdl`
   file requires adding it to `loader.kdl`.

Because of (1) and `dots`, the repo must stay at `~/H4.files`.

### Window managers

niri is the active compositor (`programs.niri.enable = true`; `programs.hyprland.enable = false`).
`config/hypr/` is a kept-but-inactive parallel setup — the two config trees duplicate keybinds and
autostart entries, so a behavioural change usually belongs in `config/niri/binds.kdl` +
`config/niri/startup.kdl` only. Hyprland-specific scripts (`scripts/mousemode.sh` uses `hyprctl`,
`scripts/dc_mute/` talks to the Hyprland IPC socket) are likewise stale under niri.

The bar/shell is noctalia (quickshell-based), configured under `config/noctalia/` including a QML
plugin in `config/noctalia/plugins/mullvad/`.

### scripts/

Each helper with Python deps is a directory containing `run.sh` + `shell.nix`; `run.sh` does
`cd /home/hagen/scripts/<name> && nix-shell --run "python3 <name>.py"`. That path is the store copy,
so **edit the repo, then `nh home switch`, then run** — running from the repo directly will use the
old code. `midivol` (MIDI fader → per-app PipeWire volume) and `edgewarp` (outputs touch in
`outputs.kdl`; 1 px strips on the shared edge warp the cursor to the physically matching x after niri
moves it across) are launched from `config/niri/startup.kdl`, as is `soundboard/run.sh` (a plain
shell script, not Python, that builds PipeWire null-sink/loopback routing via `pactl`).
`scripts/external/niri_tweaks` is a git submodule (upstream `heyoeyo/niri_tweaks`). It is the
exception to the store-copy rule: `startup.kdl` runs `niri_tilemod.py` straight from
`~/H4.files/scripts/external/niri_tweaks/`, so edits there apply on next launch without a rebuild.
