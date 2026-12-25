{
  pkgs ? import <nixpkgs> { },
}:

let
  python = pkgs.python3.withPackages (
    ps:
    let
      transcribe-cpp-native = ps.buildPythonPackage rec {
        pname = "transcribe-cpp-native";
        version = "0.6.0";
        format = "wheel";
        src = ps.fetchPypi {
          pname = "transcribe_cpp_native";
          inherit version format;
          dist = "py3";
          python = "py3";
          platform = "manylinux_2_27_x86_64.manylinux_2_28_x86_64";
          sha256 = "3e3bad2ba39de3ba6ebd3e9bee2a7a8bc50cf90e016394ba5be4d9703af90fbb";
        };
        nativeBuildInputs = [ pkgs.autoPatchelfHook ];
        buildInputs = [
          pkgs.stdenv.cc.cc.lib
          pkgs.vulkan-loader
        ];
      };
      transcribe-cpp = ps.buildPythonPackage rec {
        pname = "transcribe-cpp";
        version = "0.6.0";
        format = "wheel";
        src = ps.fetchPypi {
          pname = "transcribe_cpp";
          inherit version format;
          dist = "py3";
          python = "py3";
          sha256 = "332a5bd73a62b6d63d6b2f06e4b52d9b3c2322de3674ba34609e75947cfae6b1";
        };
        dependencies = [ transcribe-cpp-native ];
      };
    in
    [ transcribe-cpp ]
  );
in
pkgs.mkShell {
  buildInputs = [
    python
    pkgs.pipewire
    pkgs.pulseaudio
  ];
}
