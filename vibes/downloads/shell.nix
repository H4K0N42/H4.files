{
  pkgs ? import <nixpkgs> { },
}:

let
  python = pkgs.python3.withPackages (
    ps:
    let
      potracer = ps.buildPythonPackage rec {
        pname = "potracer";
        version = "0.0.4";
        format = "wheel";
        src = ps.fetchPypi {
          inherit pname version format;
          dist = "py2.py3";
          python = "py2.py3";
          sha256 = "350bb2c7c8532059165264974617d460999e0215cf2f459c0616fa8805c27ce6";
        };
        dependencies = [ ps.numpy ];
      };
      supernotelib = ps.buildPythonPackage rec {
        pname = "supernotelib";
        version = "0.7.3";
        format = "wheel";
        src = ps.fetchPypi {
          inherit pname version format;
          dist = "py3";
          python = "py3";
          sha256 = "f73080aeb5f3c428a42169d9e909113255b3c5b83d1148d07f50495d7b6ee518";
        };
        dependencies = with ps; [
          colour
          fusepy
          numpy
          pillow
          potracer
          pypng
          reportlab
          svglib
          svgwrite
        ];
      };
    in
    with ps;
    [
      numpy
      onnxruntime
      pillow
      pillow-heif
      pymupdf
      rapidocr
      supernotelib
      tokenizers
      watchfiles
    ]
  );
in
pkgs.mkShell {
  buildInputs = [
    python
    pkgs.ffmpeg
    pkgs.libarchive
  ];
}
