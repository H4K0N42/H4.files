{
  pkgs ? import <nixpkgs> { },
}:

pkgs.mkShell {
  buildInputs = [
    pkgs.alsa-lib
    (pkgs.python312.withPackages (ps: [ ps.python-rtmidi ]))
    pkgs.pulseaudio
  ];
}
