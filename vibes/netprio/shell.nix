{
  pkgs ? import <nixpkgs> { },
}:

pkgs.mkShell {
  buildInputs = [ (pkgs.python3.withPackages (ps: [ ps.pyside6 ])) ];

  # The session's Qt variables point at plugins from other Qt versions.
  shellHook = ''
    export QT_PLUGIN_PATH=${pkgs.qt6.qtbase}/lib/qt-6/plugins:${pkgs.qt6.qtwayland}/lib/qt-6/plugins:${pkgs.qt6.qtsvg}/lib/qt-6/plugins
    export NETPRIO_FONT=${pkgs.inter}/share/fonts/truetype/InterVariable.ttf
    export QT_QPA_PLATFORMTHEME= QT_STYLE_OVERRIDE=
  '';
}
