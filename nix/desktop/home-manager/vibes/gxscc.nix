{
  config,
  lib,
  pkgs,
  ...
}:
let
  gxsccDir = "${config.home.homeDirectory}/Desktop/GXSCC/gxscc";

  gxscc-open = pkgs.writeShellScript "gxscc-open" ''
    if [ $# -gt 0 ]; then
      file=$(${pkgs.coreutils}/bin/realpath "$1")
    fi
    cd ${lib.escapeShellArg gxsccDir}
    if [ -n "''${file:-}" ]; then
      exec wine gxscc.exe "$(winepath -w "$file")"
    fi
    exec wine gxscc.exe
  '';

  midiTypes = [
    "audio/midi"
    "audio/x-midi"
  ];
in
{
  xdg.desktopEntries.gxscc = {
    name = "GXSCC";
    comment = "MIDI to Sound Canvas converter";
    exec = "${gxscc-open} %f";
    terminal = false;
    type = "Application";
    categories = [
      "AudioVideo"
      "Audio"
    ];
    mimeType = midiTypes;
  };

  home.activation.gxsccMidiDefault = lib.hm.dag.entryAfter [ "linkGeneration" ] ''
    run ${pkgs.xdg-utils}/bin/xdg-mime default gxscc.desktop ${lib.concatStringsSep " " midiTypes}
  '';
}
