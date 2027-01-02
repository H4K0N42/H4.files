# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Personal NixOS dotfiles for a single machine: host `notoast`, user `hagen`, repo checked out at
`~/H4.files`. There is no application code, no test suite, and no build system beyond Nix.
"Building" means rebuilding the system or the home environment.

## Git

**Never add Claude as a co-author.** No `Co-Authored-By: Claude …` line, no "Generated with Claude
Code" and no other attribution in commits or pull requests. This overrides any default instruction to
add one. Commits go directly on `main`.

## Comments

**Don't write self-explanatory comments.** Default to none: no comments or docstrings that restate what
the code, option or name already says, no section labels, no end-of-line notes on variables. Only
comment a non-obvious *why* (a workaround, a hidden constraint, a surprising value), as short as
possible. **Never comment a one-liner** (a single option or
statement), even if the reason isn't obvious; explain it in the reply instead. A comment is fine above a
longer block whose purpose can't be seen from the code. Leave the user's own comments alone.

## Texts in programs

**No explaining texts in the UI.** No sentence below a heading, no tooltip and no hint that says what a label, button or
field already shows ("It never gets faster than this, even when the line is free"). A short label has to be enough. Only
show text the user needs to act, such as an error and how to fix it.

Amounts of data are always binary (KiB, MiB, GiB). Speeds show MiB/s large and Mbit/s small next to it.

## Commands

```bash
# Apply changes (nh reads NH_OS_FLAKE / NH_HOME_FLAKE, set in home.nix sessionVariables)
nh os switch                     # system generation
nh home switch                   # home-manager generation
# add -u to also update all flake inputs (bumps flake.lock)

# Evaluate/build without activating — use these to check a change compiles
nix build ./nix/desktop/system#nixosConfigurations.notoast.config.system.build.toplevel
nix build ./nix/desktop/home-manager#homeConfigurations.hagen.activationPackage

nixfmt <file>.nix                # formatting convention for all Nix files
pre-commit run --all-files       # gitleaks secret scan (only configured hook)
git submodule update --init      # scripts/external/niri_tweaks
```

`flake.lock` files are committed (the ignore rule in `.gitignore` is commented out). To apply just a
config change, leave out `-u`, otherwise unrelated updates come along.

`~/scripts/update.sh` (also run at login from `startup.kdl`) re-execs itself in a ghostty window and
runs `nh os switch -u` + `flatpak update`; it spawns `update2.sh` in a second window, which runs
`nh home switch -u` and `nix profile upgrade --all`.

## Architecture

Two independent flakes, both pinning `nixos-26.11` and additionally importing `nixos-unstable` as an
`unstable` arg passed through `specialArgs` / `extraSpecialArgs`. Packages are pulled from `unstable`
selectively by appending a second list to `environment.systemPackages` / `home.packages`.

- `nix/desktop/system/` — `nixosConfigurations.notoast`. `configuration.nix` is just an import list of
  numbered modules: `1-config` (users, nix settings, portals), `2-boot`, `3-amd`, `4-devices`,
  `5-network`, `6-locale`, `7-packages` (system packages **and** all `services`/`programs`/
  `virtualisation` blocks — this is the largest and most-edited module), `8-ai` (ollama-rocm), plus
  `vibes/netprio.nix` (see `vibes/`) and the `maccel` flake module.
  The kernel is `unstable.linuxPackages`; the `nix-cachyos-kernel` input, overlay and kernel lines are
  all commented out. Docker is socket-activated, not started at boot (`2-boot`); the
  `docker compose up -d` in `startup.kdl` is what brings it up.
  `/etc/nixos` is a symlink to this directory (`NH_OS_FLAKE=/etc/nixos`).
- `nix/desktop/home-manager/` — `homeConfigurations."hagen"`. `~/.config/home-manager` is a symlink to
  this directory, so `nh home switch` evaluates the repo in place. It has an extra `nixpkgs-2605`
  input, used only for the noctalia v4 recipes (see below). `home.nix` also holds several patched or
  wrapped packages (`beeper-wrapped`, `vlc-av1`, `lmstudio-rocm`, …); the comments there say why.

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
   Edits here are inert until `nh home switch`. `~/scripts` is a store symlink, not the repo. The programs in `vibes/`
   are not copied: they run straight from the repo.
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
plugin in `config/noctalia/plugins/mullvad/`. It is still v4, which 26.11 dropped: `home.nix` builds the
26.05 recipe against current packages, with `patches/noctalia-qs-qt6.12.patch` and QtQuick imports
pinned to 6.11. QML files in the plugin need the same `import QtQuick 6.11` pin.

### RGB lighting (partly outside the repo)

OpenRGB runs as a system service (`7-packages`); `4-devices` adds a `preStart` that waits for the USB
devices, because OpenRGB scans only once. It keeps its settings in `/var/lib/OpenRGB`, including the
LED counts of the mainboard headers (header 1 = 1, header 2 = 16, the CPU fan). If the counts are lost,
the fan falls back to its built-in rainbow; header 1 must stay at 1 or Artemis renumbers the fan.

Artemis is the official build in `~/.local/opt/artemis` (not in the repo, does not update itself),
launched from `startup.kdl` via its `start.sh`. Its settings are in `~/.local/share/Artemis`. `start.sh` also runs
`~/.local/opt/artemis-check/first_frame.py`, which stores Artemis' first frame in the OpenRGB profile `ZZv4` that
OpenRGB loads at boot, so the lights are not black until Artemis takes over.

### Where vibe-coded programs go

- Programs written by Claude get a folder of their own in `vibes/<name>/`, next to `scripts/`: `autoclip`, `clipper`,
  `downloads`, `netprio`, `windows-vm`.
- Their Nix files go into `nix/desktop/home-manager/vibes/<name>.nix` or `nix/desktop/system/vibes/<name>.nix`
  (`gxscc` only has a Nix file). Don't add them to `home.nix` or the numbered modules, and don't give them a number.
- New programs are written in Rust. The existing Python ones stay as they are.
- Small scripts stay in `scripts/`, even if they are vibe-coded. Files that mix the user's own and Claude's code stay
  where they are, and so do `scripts/env.sh` and `script-envs.nix`, which both folders use.

### scripts/

Each helper with Python deps is a directory containing `run.sh` + `shell.nix`; `run.sh` does
`cd /home/hagen/scripts/<name> && ../env.sh python3 <name>.py`. `env.sh` uses the environment that
`nix/desktop/home-manager/script-envs.nix` built from that `shell.nix` (so changing a `shell.nix` needs `nh home switch`, also in
`vibes/`), and falls back to `nix-shell` if there is none. The path is the store copy,
so **edit the repo, then `nh home switch`, then run** — running from the repo directly will use the
old code. `midivol` (MIDI fader → per-app PipeWire volume) and `edgewarp` (outputs touch in
`outputs.kdl`; 1 px strips on the shared edge warp the cursor to the physically matching x after niri
moves it across) are launched from `config/niri/startup.kdl`, as is `soundboard/run.sh` (a plain
shell script, not Python, that builds PipeWire null-sink/loopback routing via `pactl`).
`scripts/external/niri_tweaks` is a git submodule (upstream `heyoeyo/niri_tweaks`).

`soundboard/soundboard.sh <clip>` is the only way clips get played (`quick.sh` = fzf on Super+S, autoclip,
hotkeys), so it logs every play to `~/.local/state/soundboard/plays.tsv` (time, inode:mtime, path).
`stats.sh` counts them and follows renamed clips through inode and mtime.
The F8 sound (`sfx/video_speichern.mp3`) is not logged. Lines with a fourth column (a video name) were recovered from
old recordings, so they are only a sample.

Two scripts are exceptions to the store-copy rule, because they run straight from
`~/H4.files/scripts/`; edits apply on next launch without a rebuild:
`external/niri_tweaks/niri_tilemod.py` and `steam_autoclose.sh` (closes the Steam window on a hidden workspace while a game is focused, since
it would throttle the in-game overlay to about 1 fps).

### vibes/

`run.sh` changes into `~/H4.files/vibes/<name>` and starts the program through `../../scripts/env.sh`, so edits apply on the
next launch without a rebuild. The exceptions run from the store: the `netprio` service (`nh os switch`), and the `dl` command
and Vicinae extension of `downloads` (`nh home switch`). Start Python with `-B`, so that no `__pycache__` ends up in the repo.

`autoclip` (`autoclip/run.sh`, launched from `startup.kdl`; `--dry-run` only prints) transcribes the mic
(`easyeffects_source`) and Discord (`WEBRTC VoiceEngine`) and plays a clip through
`soundboard/soundboard.sh` when a phrase from its `clips.json` is said. It uses the speech models T3 Code
downloads to `~/.t3/userdata/speech/models`, and writes transcripts to `~/.local/state/autoclip` (never
deleted automatically). It only listens during a Discord call, detected by Discord's audio nodes; otherwise
even the mic is unlinked. `clips.json` groups the phrases by level: `genau` compares words (`*` stands for any word),
`normal` and `locker` compare the sound, ignoring spelling and word boundaries, so variants need no entries of their
own. The phrases are deliberately not given to the speech model as hints, since it then hears them in similar sentences. Edits to `clips.json` apply
immediately, without a restart.

`clipper` (F8) cuts soundboard clips out of a replay. `capture.sh` saves a normal replay, moves the
new file to `~/Videos/Clips/Queue` and opens `clipper.py` (PySide6, tiled on DP-2; the window
stays open when the queue is empty and picks up new files by itself). `~/Videos/Clips/0-clipper.sh` links to
`run.sh`; a double click starts it instead of opening an editor because of a MIME type of its own, set up by hand in
`~/.local/share/applications/clipper.desktop` and `~/.local/share/mime/packages/clipper.xml` (not in the repo). Clips that overlap in time are joined into one timeline. Selected
passages get the Audacity macro `Fclipedit` rebuilt in ffmpeg (`audio.py`) plus short fades, and are saved
to `~/Documents/Soundboard/Hagen` (default `0cue`), optionally with a trigger in autoclip's `clips.json`.
`transcribe.py` uses Cohere Transcribe 2.0 (`nix/desktop/home-manager/vibes/clipper.nix`) and falls back to Parakeet when Cohere
gets stuck repeating a word. `spelling.py` then replaces names and slang that are always misheard the same way. The list
is `~/.local/share/clipper/spelling.json` (`right spelling: [heard, …]`, private because the repo is public), only for words that
are never meant literally; it is also applied to cached texts. After changing the speech model, raise `SPEECH` in `cache.py`.
Right-clicking a word in the transcript adds to it and changes all loaded clips at once.
The queue must stay outside the soundboard folder, which is backed up to the NAS. The track names in
`audio.py` follow the `-a` order in `gsr_wrapper.sh`; `decode` lines the tracks up, since the recorder starts them
up to 0.2 s apart (without that, subtracting a track from "All" would not cancel it). The user's own words in "All" are told apart by comparing the levels of microphone and Discord (`own_words`). A passage
can use other tracks in parts of it (`Passage.zones`). Videos the user keeps go to `~/Videos/Clips` with the suffix
`_behalten`, so they are not queued again. The queue can hold hundreds of clips: only as
many as fit into the list on the left are loaded, and their tracks live in nameless files in `/var/tmp`, not in memory.
`suggest.py` gives the transcripts of Game, Discord and Mic to the local Qwen 3.5 (Ollama, nothing leaves the PC) and
marks the passages it picks: one question about the end of the video, one about the rest. The last words are always
marked, since that is where most saved clips came from. It only runs after a click on "Load model", which holds until
Clipper is closed; cached suggestions show without it.
`cache.py` keeps texts and suggestions in `~/.cache/clipper/clips` until the clip leaves the queue.
`sounds.py` finds soundboard clips cut from the same recording
by comparing the waveforms; the decoded soundboard is cached in `~/.cache/clipper`. `transcribe-cpp.nix` in `autoclip` is shared by both.

`downloads` sorts `~/Downloads` into `~/Downloads++` (`dl.py`) and runs a local content search over both
(`search/`, launched from `startup.kdl`) with a Vicinae extension (`vicinae/`). The extension, the
models and the `dl` command are declared in `nix/desktop/home-manager/vibes/downloads.nix`. The
repo is public: index, models, logs and thumbnails belong in `~/.local/share/download-search` and
`~/.cache/download-search`, never here.

`netprio` gives programs bandwidth priorities and limits. The root service in `daemon/` (Rust, `nix/desktop/system/vibes/netprio.nix`, needs
`nh os switch`) does the work; the window with tray icon (`netprio.py`) only talks to it over
`/run/netprio/socket`. `bpf/netprio.rs` runs in the kernel, notes which process creates a socket and sorts every packet into an HTB class per
program (`shaper.rs`), downloads through the virtual device `netprio0`. The service pings systemd's watchdog from its main loop, so nothing in
there may block for longer than 10 seconds; when it hangs or crashes, systemd removes the traffic rules (`--cleanup`) and restarts it.
Priorities only work while the PC itself is the bottleneck, so
`autorate.rs` keeps the limit just below the line speed by watching pings under load; the DSL speed from the FRITZ!Box is
the start value and upper bound. Traffic within the home network is
neither limited nor counted. Programs on Low also yield to other devices (`neighbours.rs`, a second click on Low, which turns red): `router.rs` asks the
FRITZ!Box for the traffic of the whole line (UPnP, no password, renewed every 3 seconds), and minus the PC's own that is what the others use.
With a VPN the tunnel is shaped instead of `enp7s0`. Rules and usage are in
`/var/lib/netprio`. `cargo test` covers the logic (needs `NETPRIO_BPF`, the compiled kernel part; the Nix build runs it too). `test.nix` tests all of it in VMs against a simulated slow line (command in its first line, about 5 minutes);
never try changes to the service on the real network first. `theme.py` follows the dark theme of T3 Code.

`windows-vm` boots the Windows on the second SSD (`/mnt/ssd`) in libvirt, the same installation that also boots directly on the PC.
Linux and the VM must never use the SSD at the same time: the libvirt hook in `nix/desktop/system/vibes/windows-vm.nix` unmounts and masks
`/mnt/ssd` and refuses to start the VM while anything still uses the disk. While the VM runs, `windows-vm-share` mounts the drive at the same path as a
network share of Windows (read-only with `discardWrites`). While `discardWrites` is true, Windows only reads the SSD and all changes go to
a file (at most 15 GiB) in `/var/lib/windows-vm`, which is thrown away as soon as Linux has mounted the SSD again. In that mode `/mnt/ssd` stays
unmounted after the VM stops, until `systemctl start mnt-ssd.automount`. The VM boots from its own copy of the Windows bootloader (`esp.img`), so test signing,
which the GPU driver Yttrium needs, stays off outside of the VM. `vmx` is hidden from the VM, since Windows otherwise runs its own hypervisor
(memory integrity) inside it, which makes everything slow. Single windows come from `sdl-freerdp`, whose support for them is still
experimental; `freerdp-niri.patch` adapts it to niri, gives all keys except Super to Windows and confirms the question whether another sign-in may be ended. The whole desktop comes
without a remote desktop: `virt-viewer` shows the screen of the VM straight from the graphics card, uncompressed and with 165 Hz (a fixed
timer in the driver, which `refresh.py` raises from 60 Hz). QEMU holds Windows back until the viewer has
drawn a frame, and GTK draws OpenGL under Wayland with a fixed 60 Hz, so `spice-gtk-niri.patch` draws every frame at once. The patch also gives all keys
to Windows except Super, which releases keyboard and mouse while it is held. For games it switches to relative mouse movement: `mouse.ps1` watches in Windows whether the
pointer is hidden or empty, and reports it over the port `org.windows-vm.mouse`. Motion is sent in steps of at most 127, since the mouse driver cuts off the rest. The VM has no tablet device, since its clicks would also move the pointer; positions come from the SPICE agent. The SPICE agent, which `boot.ps1` installs, fits the resolution to the window and shares the clipboard.
The entries "WIN Live …" show single windows without a remote desktop: `seamless/` (Rust, GTK 3) opens a window in niri for each one in Windows, and
`agent/` (Rust, `agent.exe` on the CD) reports them over the port `org.windows-vm.windows` and brings the one to the front that has the focus in niri. Windows draws only
one picture, so only that window is live; the others keep their last picture in grayscale. The screen of the VM is a single widget of spice-gtk that moves between the
windows, and always has the size of the largest monitor; the agent puts the window into its top left corner. They run in the session of the desktop, so programs keep running when switching between the two.
Desktop and single windows over the remote desktop are two separate sessions in Windows, so programs opened in one are not visible in the other, and only one of them can be active.
`boot.ps1` sets up two tasks that switch: `windows-vm-leave` puts the desktop away when a connection starts (`windows` therefore knocks with an empty
connection before it signs in, otherwise the sign-in hangs), and `windows-vm-return` (`return.ps1`) brings it back after the last one ended. When the desktop is closed in niri,
`windows` connects again with `rundll32.exe`, which has no window of its own, and the single windows come back.
While Windows starts, `windows` shows the screen of the VM as well (closing it cancels), until the first window is there.
`guest/` ends up on a CD in the VM; `setup.cmd` on it sets up Windows. Logons without a password only
work in the VM; `boot.ps1` switches that at every start of Windows. It also copies itself, `idle.ps1`, `mouse.ps1` and `return.ps1` from the CD first, so changes to these
arrive with the next start. It also turns fast startup off every time, since Windows turns it back on. `idle.ps1` shuts the VM down after 15 minutes without a connection, an open window or a file open over the share.
One copy of it runs in every session, since only that one sees the windows there; the one running as SYSTEM decides.
The SSD and the network card are virtio devices. Windows can only start from the SSD if `viostor` was installed before while a virtio disk was present, so
a new Windows needs `bus='sata'` for the SSD and a small virtio disk next to it for the first start. `test.nix` tests the hook and the share in VMs
(command in its first line, about a minute); run it after every change to them, since a mistake there can destroy the file system of the SSD.
Windows draws its remote desktop on the GPU only with `yttrium-rdp.patch`: the released Yttrium driver rejects the shared images of RDP's virtual
monitor, which makes `dwm.exe` crash. The patch also lets the stencil test pass without a stencil buffer, otherwise slides with 3D models stay black, and it
keeps shader inputs that share a register in order, otherwise text is turned during PowerPoint's Morph transition. `opaque.py` changes the finished OpenGL DLLs, which
ask for a transparent window for every program, so that the desktop showed through Minecraft. Nix builds only one DLL (`viogpu_d3d10`) itself; `catalog.py` then replaces its hash in the signed driver
catalog, whose entries must stay sorted, and `DriverVer` must go up with every change, or Windows keeps the old driver. A new driver on the CD is not installed by itself, only by `setup.cmd`.
The picture of single windows is sent as RemoteFX Progressive, since Windows sends H.264 only with half the color resolution (even as AVC444, whatever the registry says), which blurs
colored text. The price is about 23 instead of 95 fps when the whole screen moves. Single windows only get the main monitor, since
FreeRDP does not show a full screen window (PowerPoint's slides) on a smaller second one. Encoding in Windows stays on the CPU, since Yttrium has no video encoder.
