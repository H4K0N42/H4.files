{
  pkgs ? import <nixpkgs> { },
}:

pkgs.mkShell {
  buildInputs = [
    (pkgs.python3.withPackages (ps: [
      ps.numpy
      ps.pyside6
      (import ../autoclip/transcribe-cpp.nix { inherit pkgs ps; })
    ]))
    pkgs.ffmpeg
    pkgs.pipewire
  ];

  # The session's Qt variables point at plugins from other Qt versions.
  QT_PLUGIN_PATH = "${pkgs.qt6.qtbase}/lib/qt-6/plugins:${pkgs.qt6.qtwayland}/lib/qt-6/plugins";
  CLIPPER_FONT = "${pkgs.inter}/share/fonts/truetype/InterVariable.ttf";
  QT_QPA_PLATFORMTHEME = "";
  QT_STYLE_OVERRIDE = "";
}
