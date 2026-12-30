{
  pkgs ? import <nixpkgs> { },
}:

pkgs.mkShell {
  buildInputs = [
    (pkgs.python3.withPackages (ps: [ (import ./transcribe-cpp.nix { inherit pkgs ps; }) ]))
    pkgs.pipewire
    pkgs.pulseaudio
  ];
}
