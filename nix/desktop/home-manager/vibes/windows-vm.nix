{
  lib,
  pkgs,
  unstable,
  ...
}:
let
  # 3.35.1 fixes single windows under Wayland, such as missing ones and the logon covering both monitors.
  freerdp = unstable.freerdp.overrideAttrs (old: rec {
    version = "3.35.1";
    src = pkgs.fetchFromGitHub {
      owner = "FreeRDP";
      repo = "FreeRDP";
      rev = version;
      hash = "sha256-BNd4saUjgTAxCH1B6DMjNlTvGFkp/cgmecvIR30qaGI=";
    };
    patches = (old.patches or [ ]) ++ [ ../../../../vibes/windows-vm/freerdp-niri.patch ];
    # OpenH264 would be preferred over FFmpeg, but only decodes on the CPU.
    cmakeFlags = old.cmakeFlags ++ [
      "-DWITH_FFMPEG_HWACCEL=ON"
      "-DWITH_OPENH264=OFF"
    ];
  });

  spice-gtk = pkgs.spice-gtk.overrideAttrs (old: {
    patches = (old.patches or [ ]) ++ [ ../../../../vibes/windows-vm/spice-gtk-niri.patch ];
  });

  viewer = (pkgs.virt-viewer.override { inherit spice-gtk; }).overrideAttrs (old: {
    postPatch = (old.postPatch or "") + ''
      sed -i '/<object class="GtkHeaderBar" id="header">/{n;s/True/False/}' src/resources/ui/virt-viewer.ui
      # The agent in Windows starts again when someone signs in, and only gets the size of the window if it is sent once more.
      substituteInPlace src/virt-viewer-session-spice.c --replace-fail \
        'virt_viewer_signal_connect_object(channel, "notify::agent-connected",' \
        'g_signal_connect(channel, "main-agent-update", G_CALLBACK(spice_main_channel_send_monitor_config), NULL);
              virt_viewer_signal_connect_object(channel, "notify::agent-connected",'
    '';
  });

  seamless = pkgs.rustPlatform.buildRustPackage {
    name = "windows-vm-seamless";
    src = ../../../../vibes/windows-vm/seamless;
    cargoLock.lockFile = ../../../../vibes/windows-vm/seamless/Cargo.lock;
    nativeBuildInputs = [
      pkgs.pkg-config
      pkgs.wrapGAppsHook3
    ];
    buildInputs = [
      pkgs.gtk3
      pkgs.libvirt
      pkgs.spice-protocol
      spice-gtk
    ];
    meta.mainProgram = "windows-vm-seamless";
  };

  windows = pkgs.writeShellApplication {
    name = "windows";
    runtimeInputs = [
      freerdp
      pkgs.gawk
      pkgs.jq
      pkgs.libnotify
      pkgs.libvirt
      pkgs.netcat
      pkgs.procps
      seamless
      viewer
    ];
    text = ''
      export LIBVIRT_DEFAULT_URI=qemu:///system
      fail() {
        notify-send -u critical Windows "$1"
        exit 1
      }

      if [ "''${1:-}" = stop ]; then
        if [ "$(virsh domstate windows)" != running ]; then exit; fi
        systemctl stop windows-vm-share
        virsh shutdown windows
        for _ in {1..90}; do
          if [ "$(virsh domstate windows)" != running ]; then exit; fi
          sleep 1
        done
        systemctl start windows-vm-share
        fail "Windows fährt nicht herunter. Ist noch ein Dokument offen?"
      fi

      ready() {
        ip=$(virsh domifaddr windows 2>/dev/null | awk '/ipv4/ { sub("/.*", "", $4); print $4; exit }')
        [ -n "$ip" ] && nc -z -w 1 "$ip" 3389
      }

      viewer=(virt-viewer --attach --domain-name --spice-disable-usbredir)

      # Shows the start of Windows until the first window is there. $$ becomes sdl-freerdp at the end.
      starting() {
        "''${viewer[@]}" --name=WindowsBoot --auto-resize=never --spice-disable-audio windows &
        while kill -0 $$ 2>/dev/null && kill -0 $! 2>/dev/null; do
          if niri msg --json windows | jq -e "any(.[]; .pid == $$)" >/dev/null; then
            kill $!
            return
          fi
          sleep 0.5
        done
        if ! kill -0 $$ 2>/dev/null; then
          kill $!
        elif wait $!; then
          kill $$
        fi
      }

      if [ "$(virsh domstate windows)" != running ]; then
        error=$(virsh start windows 2>&1) || fail "$error"
      fi

      # Windows shows either the desktop or single windows. Those that were open before the desktop come
      # back when it is closed.
      state=$XDG_RUNTIME_DIR/windows-rdp
      connection='^[^ ]*sdl-freerdp /v:'
      desktop='virt-viewer.* --name=Windows |windows-vm-seamless'

      if [ "''${1:-}" = seamless ]; then
        echo $$ > "$state"
        pkill -f "$connection" || true
        pkill -f 'virt-viewer.* --name=Windows ' || true
        exec windows-vm-seamless "$2"
      fi

      if [ $# -eq 0 ]; then
        restore=0
        if pgrep -f "$connection" >/dev/null; then restore=1; fi
        echo "$$ $restore" > "$state"
        pkill -f "$connection" || true
        pkill -f "$desktop" || true
        "''${viewer[@]}" --name=Windows --auto-resize=always windows
        # Connecting for a program without a window is enough to get all the others back.
        if [ "$(cat "$state")" = "$$ 1" ] && [ "$(virsh domstate windows)" = running ]; then
          exec "$0" 'C:\Windows\System32\rundll32.exe' Windows
        fi
        exit
      fi

      if ! ready; then
        starting &
        # Windows sometimes repairs its file system or installs updates first.
        for _ in {1..1800}; do
          if ready; then break; fi
          sleep 1
        done
        ready || fail "Remotedesktop antwortet nicht"
      fi

      echo $$ > "$state"
      pkill -f "$desktop" || true
      pkill -f "$connection" && sleep 0.5

      # The start of a connection makes Windows put the desktop away (windows-vm-leave in boot.ps1). Signing
      # in before that is done hangs.
      printf '\x03\x00\x00\x13\x0e\xe0\x00\x00\x00\x00\x00\x01\x00\x08\x00\x03\x00\x00\x00' | nc -w 1 "$ip" 3389 >/dev/null || true
      sleep 0.5

      # Under X11 only the part of a window above the height of the main monitor is drawn when another
      # monitor sits above it.
      export SDL_VIDEODRIVER=wayland
      # Otherwise closing the last window ends the connection before Windows can ask about unsaved changes.
      export SDL_QUIT_ON_LAST_WINDOW_CLOSE=0
      # With two monitors PowerPoint shows slides on the second one, where FreeRDP does not display them.
      monitor=$(sdl-freerdp /list:monitor | awk -F '[][]' '/\*/ { print $2 }')
      exec sdl-freerdp "/v:$ip" /u:Hagen /p: /sec:nla /cert:ignore /gdi:hw /gfx:progressive /sound +clipboard \
        "/kbd:layout:0x00000407,lang:0x0407,remap:0x15b=0x0,remap:0x15c=0x0" \
        "/app:program:$1,name:$2" /multimon "/monitors:$monitor"
    '';
  };

  officeFolder = ''C:\Program Files\Microsoft Office\root\Office16'';

  office = name: program: {
    name = "WIN ${name}";
    exec = toString (
      pkgs.writeShellScript "windows-${program}" ''
        exec ${lib.getExe windows} '${officeFolder}\${program}' ${name}
      ''
    );
    categories = [ "Office" ];
  };

  live = name: program: {
    name = "WIN Live ${name}";
    exec = toString (
      pkgs.writeShellScript "windows-live-${name}" ''
        exec ${lib.getExe windows} seamless '${program}'
      ''
    );
  };
in
{
  home.packages = [ windows ];

  # The viewer replaces the link with a file of its own.
  xdg.configFile."virt-viewer/settings" = {
    force = true;
    text = ''
      [virt-viewer]
      ask-quit=false
    '';
  };

  xdg.configFile."freerdp/sdl-freerdp.json".text = builtins.toJSON {
    SDL_KeyModMask = [ "KMOD_NONE" ];
  };

  xdg.desktopEntries = {
    windows-word = office "Word" "WINWORD.EXE";
    windows-excel = office "Excel" "EXCEL.EXE";
    windows-powerpoint = office "PowerPoint" "POWERPNT.EXE";
    windows-live-word = live "Word" "${officeFolder}\\WINWORD.EXE";
    windows-live-excel = live "Excel" "${officeFolder}\\EXCEL.EXE";
    windows-live-powerpoint = live "PowerPoint" "${officeFolder}\\POWERPNT.EXE";
    windows-live-explorer = live "Explorer" "C:\\";
    windows-desktop = {
      name = "WIN Desktop";
      exec = lib.getExe windows;
    };
    windows-stop = {
      name = "WIN Exit";
      exec = "${lib.getExe windows} stop";
    };
  };
}
