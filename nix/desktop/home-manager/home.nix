{
  pkgs,
  unstable,
  inputs,
  ...
}:
let
  dots = builtins.toPath ../../..;

  # LM Studio's ROCm backend links against the ROCm libs it downloads into
  # ~/.lmstudio/extensions/backends/vendor, but nothing puts that dir on the
  # loader path, and those libs need libelf/libzstd which the AppImage FHS lacks.
  lmstudio-rocm = pkgs.symlinkJoin {
    name = "lmstudio-rocm";
    paths = [ pkgs.lmstudio ];
    nativeBuildInputs = [ pkgs.makeWrapper ];
    postBuild = ''
      wrapProgram $out/bin/lm-studio \
        --prefix LD_LIBRARY_PATH : ${
          pkgs.lib.makeLibraryPath [
            pkgs.elfutils
            pkgs.zstd
          ]
        } \
        --run 'for d in "$HOME"/.lmstudio/extensions/backends/vendor/linux-llama-rocm-vendor-*; do [ -d "$d" ] && export LD_LIBRARY_PATH="$d''${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"; done'
    '';
  };

  # Beeper's sandbox runs with bwrap --die-with-parent. niri's launching process
  # exits right after spawning, which randomly killed Beeper on startup (about 1
  # in 3). Not exec'ing keeps this shell around as its parent.
  beeper-wrapped = pkgs.symlinkJoin {
    name = "beeper-wrapped";
    paths = [ pkgs.beeper ];
    postBuild = ''
      rm $out/bin/beeper
      cat > $out/bin/beeper <<'EOF'
      #!${pkgs.runtimeShell}
      ${pkgs.beeper}/bin/beeper "$@"
      exit $?
      EOF
      chmod +x $out/bin/beeper
    '';
  };

  # nixpkgs builds VLC without its native dav1d decoder, so AV1 falls back to
  # avcodec's libdav1d wrapper, which deadlocks in VLC 3 (black video).
  vlc-av1 = pkgs.vlc.overrideAttrs (old: {
    buildInputs = old.buildInputs ++ [ pkgs.dav1d ];
  });

  # Minecraft 26.x replaced GLFW with SDL3 and added a Vulkan backend, but the
  # nixpkgs wrapper's LD_LIBRARY_PATH still only covers GLFW's libs, so the game
  # finds neither libvulkan nor the X11/Wayland libs SDL dlopens.
  noriskclient-sdl = unstable.noriskclient-launcher.overrideAttrs (old: {
    runtimeDependencies =
      old.runtimeDependencies
      + ":"
      + pkgs.lib.makeLibraryPath (
        with unstable;
        [
          vulkan-loader
          wayland
          libdecor
          libxkbcommon
          libxi
          libxfixes
          libxscrnsaver
          libxtst
        ]
      );
  });

  # noctalia v4 was dropped in 26.11 (only v5 `noctalia` remains). Build the
  # 26.05 recipes against the current package set: the prebuilt 26.05 binary
  # links an older mesa-libgbm than the system driver, and mesa refuses the
  # mismatch ("EGL not available" -> no layer-shell surfaces).
  noctalia-shell-v4 =
    let
      byName = "${inputs.nixpkgs-2605}/pkgs/by-name/no";
    in
    (pkgs.callPackage "${byName}/noctalia-shell/package.nix" {
      # Qt 6.12 rejects the opaque-pointer metatypes ("Meta Types must be fully
      # defined"). Backport of quickshell 5d5d498 ("use MOC includes instead of
      # opaque pointer definitions"), rebased onto noctalia-qs 0.0.12.
      noctalia-qs = (pkgs.callPackage "${byName}/noctalia-qs/package.nix" { }).overrideAttrs (old: {
        patches = (old.patches or [ ]) ++ [ ./patches/noctalia-qs-qt6.12.patch ];
      });
    }).overrideAttrs
      (old: {
        # Qt 6.12 added a QtQuick `Color` singleton that shadows noctalia's
        # qs.Commons `Color`. Pin the import to 6.11 so it isn't imported;
        # QtQuick.Window re-exports QtQuick at its own version, so pin it too.
        # (config/noctalia/plugins/* carry the same pin.)
        postPatch = (old.postPatch or "") + ''
          find . -name '*.qml' -exec sed -i -E 's/^(\s*)import (QtQuick|QtQuick\.Window)\s*$/\1import \2 6.11/' {} +
        '';
      });
in
{
  # Home Manager needs a bit of information about you and the paths it should
  # manage.
  home.username = "hagen";
  home.homeDirectory = "/home/hagen";

  programs.bash = {
    enable = true;
    initExtra = ''
      alias y="z"
      # echo
      # fastfetch -s Title:Separator:OS:Host:Kernel:Uptime:Packages:Shell:CPU:GPU:Memory:Swap:Disk:LocalIp:Locale:Break:Colors
    '';
  };
  programs.zoxide = {
    enable = true;
    enableBashIntegration = true;
  };
  programs.ghostty.enable = true;
  programs.superfile.enable = true;
  programs.vicinae.enable = true;

  programs.mpv = {
    enable = true;
    scripts = with pkgs.mpvScripts; [
      uosc
      thumbfast
      autoload
      evafast
      mpv-webm
      mpv-cheatsheet-ng
    ];
    config = {
      hwdec = "auto-safe";
      keep-open = "yes";
    };
  };

  nixpkgs.config.allowUnfree = true;
  nixpkgs.config.allowBroken = false;

  home.packages =
    (with pkgs; [
      prismlauncher
      blockbench
      texliveFull
      yubioath-flutter
      cryptomator
      arduino-ide
      github-desktop
      zenity
      cool-retro-term
      kdePackages.filelight
      ncdu
      kdePackages.ark
      nautilus
      nautilus-open-any-terminal
      sushi
      code-nautilus
      celluloid
      htop
      playerctl
      geary
      kiwix
      rustup
      mission-center
      wl-clipboard
      slurp
      alsa-utils
      alsa-lib
      ffmpeg-full
      flatpak-builder
      gcc
      fzf
      gitFull
      git-lfs
      wget
      unzip
      curl
      nixd
      gimp3-with-plugins
      gimp3Plugins.gmic
      imagemagick
      clipse
      file-roller
      jq
      vlc-av1
      trash-cli
      xdg-desktop-portal
      killall
      pulseaudio
      scrcpy
      android-tools
      grimblast
      localsend
      chromium
      element-desktop
      upscayl
      obsidian
      gnome-calculator
      simple-scan
      filezilla
      burpsuite
      linux-wallpaperengine
      crosspipe
      kdePackages.kleopatra
      kdePackages.kdenlive
      nomacs
      protonup-qt
      dialog
      freerdp
      iproute2
      libnotify
      netcat-openbsd
      onlyoffice-desktopeditors
      gearlever
      dunst
      reaper
      sqlitebrowser
      losslesscut-bin
      gitleaks
      pre-commit
      chatterino7
      pkgs.kdePackages.kate
      meld
      remmina
      nwg-look
      neovim
      lazygit
      dig
      motrix
      osu-lazer-bin
      lmstudio-rocm
      zrythm
      bottles
      lmms
      ardour
      wireshark
      handbrake
      zoom-us
      mesa-demos
      proton-vpn
      fd
      gh
      davinci-resolve
      aseprite
      tidal-hifi
      xrandr
      beeper-wrapped
      iftop
      iotop
      gotop
      unigine-superposition
      (inputs.zen-browser.packages."${stdenv.hostPlatform.system}".default.override {
        nativeMessagingHosts = [ pkgs.firefoxpwa ];
      })
      (discord.override {
        withVencord = true;
      })
      ###############
      # (pkgs.writeShellScriptBin "beeper" "exec ${beeper}/bin/beeper --enable-features=UseOzonePlatform --ozone-platform=x11")
    ])
    ++ [
      unstable.audacity_3
      unstable.mcaselector
      unstable.stoat-desktop
      noriskclient-sdl
      unstable.heroic
      unstable.yt-dlp
      unstable.claude-code
      noctalia-shell-v4
      # unstable.winboat
    ];

  xdg.desktopEntries."NoRisk Launcher" = {
    name = "NoRiskClient Launcher";
    comment = "Launcher for NoRiskClient";
    exec = "env SDL_VIDEODRIVER=wayland noriskclient-launcher-v3";
    icon = "noriskclient-launcher-v3";
    terminal = false;
    type = "Application";
    categories = [ "Game" ];
    mimeType = [ "x-scheme-handler/norisk" ];
    settings = {
      StartupWMClass = "noriskclient-launcher-v3";
      Keywords = "nrc;minecraft;mc;";
    };
  };

  # xdg.desktopEntries.badlion-launcher = {
  #   name = "Badlion Launcher";
  #   genericName = "Badlion Client";
  #   comment = "Launch Badlion via custom script";
  #   exec = "bash ${config.home.homeDirectory}/scripts/launch-badlion.sh";
  #   terminal = false;
  #   type = "Application";
  #   categories = [
  #     "Game"
  #     "Utility"
  #   ];
  #   icon = "application-x-executable"; # Or a proper icon if you have one
  # };

  # Home Manager is pretty good at managing dotfiles. The primary way to manage
  # plain files is through 'home.file'.
  home.file = {
    ".icons".source = "${dots}/icons";
    ".themes".source = "${dots}/themes";
    "scripts".source = "${dots}/scripts";
    ".config/ghostty/config".source = "${dots}/config/ghostty";
    ".config/hypr" = {
      source = "${dots}/config/hypr";
      onChange = "/run/current-system/sw/bin/hyprctl reload";
    };
    ".config/waybar".source = "${dots}/config/waybar";
    ".config/niri/config.kdl".source = "${dots}/config/niri/config.kdl";
    ".config/niri/tilemod_config.toml".source = "${dots}/config/niri/tilemod_config.toml";

    ".local/bin/java8".source = "${pkgs.temurin-bin-8}/bin/java";
    ".local/bin/java17".source = "${pkgs.temurin-bin-17}/bin/java";
    ".local/bin/java21".source = "${pkgs.temurin-bin-21}/bin/java";
    ".local/bin/java25".source = "${pkgs.temurin-bin-25}/bin/java";
  };

  # Home Manager can also manage your environment variables through
  # 'home.sessionVariables'. These will be explicitly sourced when using a
  # shell provided by Home Manager. If you don't want to manage your shell
  # through Home Manager then you have to manually source 'hm-session-vars.sh'
  # located at either
  #
  #  ~/.nix-profile/etc/profile.d/hm-session-vars.sh
  #
  # or
  #
  #  ~/.local/state/nix/profiles/profile/etc/profile.d/hm-session-vars.sh
  #
  # or
  #
  #  /etc/profiles/per-user/hagen/etc/profile.d/hm-session-vars.sh
  #

  home.sessionPath = [
    "$HOME/.local/bin"
  ];

  home.sessionVariables = {
    NIXPKGS_ALLOW_UNFREE = "1";
    NIXOS_OZONE_WL = "1";
    TERMINAL = "ghostty";
    PROTON_ENABLE_WAYLAND = "1";
    NH_OS_FLAKE = "/etc/nixos";
    NH_HOME_FLAKE = "/home/hagen/.config/home-manager";
  };
  # This value determines the Home Manager release that your configuration is
  # compatible with. This helps avoid breakage when a new Home Manager release
  # introduces backwards incompatible changes.
  #
  # You should not change this value, even if you update Home Manager. If you do
  # want to update the value, then make sure to first check the Home Manager
  # release notes.
  home.stateVersion = "25.05"; # Please read the comment before changing.
}
