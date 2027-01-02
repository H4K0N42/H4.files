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
      pkgs.zenity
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

      # For single windows, $$ becomes sdl-freerdp at the end. A start takes about 36 seconds.
      loading() {
        SECONDS=0
        while kill -0 $$ 2>/dev/null; do
          if niri msg --json windows | jq -e "any(.[]; .pid == $$ or .app_id == \"Windows\")" >/dev/null; then break; fi
          echo $((SECONDS < 36 ? SECONDS * 95 / 36 : 95))
          sleep 0.5
        done | zenity --progress --auto-close --width=360 --title="$1" --text="Windows startet" || kill $$
      }

      if ! ready; then
        loading "''${2:-Windows}" &
        if [ "$(virsh domstate windows)" != running ]; then
          error=$(virsh start windows 2>&1) || fail "$error"
        fi
        for _ in {1..90}; do
          if ready; then break; fi
          sleep 1
        done
        ready || fail "Remotedesktop antwortet nicht"
      fi

      args=("/v:$ip" /u:Hagen /p: /sec:nla /cert:ignore /gdi:hw "/gfx:AVC420,AVC444,progressive,RFX" /sound +clipboard -grab-keyboard
        "/kbd:layout:0x00000407,lang:0x0407,remap:0x15b=0x0,remap:0x15c=0x0")
      if [ $# -gt 0 ]; then
        # With two monitors PowerPoint shows slides on the second one, where FreeRDP does not display them.
        monitor=$(SDL_VIDEODRIVER=wayland sdl-freerdp /list:monitor | awk -F '[][]' '/\*/ { print $2 }')
        args+=("/app:program:$1,name:$2" /multimon "/monitors:$monitor")
        # Otherwise closing the last window ends the connection before Windows can ask about unsaved changes.
        export SDL_QUIT_ON_LAST_WINDOW_CLOSE=0
      else
        args+=(/dynamic-resolution /wm-class:Windows)
      fi

      # Single windows that were open before the desktop come back when it is closed.
      state=$XDG_RUNTIME_DIR/windows-rdp
      connection='^[^ ]*sdl-freerdp /v:'
      restore=0
      if [ $# -gt 0 ]; then
        restore=1
      elif pgrep -f "$connection" >/dev/null && [ -e "$state" ]; then
        read -r _ restore < "$state"
      fi
      echo "$$ $restore" > "$state"

      # Windows allows one connection at a time, and while the old one is open it asks there for permission.
      # Programs keep running in between.
      pkill -f "$connection" && sleep 0.5
      # Under X11 only the part of a window above the height of the main monitor is drawn when another
      # monitor sits above it.
      export SDL_VIDEODRIVER=wayland
      if [ $# -gt 0 ]; then exec sdl-freerdp "''${args[@]}"; fi

      code=0
      sdl-freerdp "''${args[@]}" || code=$?
      # 145 means that the window was closed here, not that Windows ended the connection. Connecting for a
      # program without a window is enough to get all the others back.
      if [ "$code" = 145 ] && [ "$(cat "$state")" = "$$ 1" ] && ready; then
        exec "$0" 'C:\Windows\System32\rundll32.exe' Windows
      fi
    '';
  };

  office = name: program: {
    name = "WIN ${name}";
    exec = toString (
      pkgs.writeShellScript "windows-${program}" ''
        exec ${lib.getExe windows} 'C:\Program Files\Microsoft Office\root\Office16\${program}' ${name}
      ''
    );
    categories = [ "Office" ];
  };
in
{
  home.packages = [ windows ];

  xdg.desktopEntries = {
    windows-word = office "Word" "WINWORD.EXE";
    windows-excel = office "Excel" "EXCEL.EXE";
    windows-powerpoint = office "PowerPoint" "POWERPNT.EXE";
    windows-desktop = {
      name = "WIN Desktop";
      exec = lib.getExe windows;
    };
    windows-stop = {
      name = "WIN Close";
      exec = "${lib.getExe windows} stop";
    };
  };
}
