{ pkgs, lib, ... }:
let
  environments = {
    edgewarp = ../../../scripts;
    midivol = ../../../scripts;
    autoclip = ../../../vibes;
    clipper = ../../../vibes;
    downloads = ../../../vibes;
    netprio = ../../../vibes;
  };

  scriptEnv =
    name: folder:
    let
      shell = import "${folder}/${name}/shell.nix" { inherit pkgs; };
      # mkShell keeps only the dev outputs of its packages, which contain no programs.
      path = lib.concatMapStringsSep ":" (package: "${package.bin or package.out}/bin") shell.buildInputs;
    in
    pkgs.writeShellScript "${name}-env" ''
      export PATH=${path}:$PATH
      ${shell.shellHook}
      exec "$@"
    '';
in
{
  home.file = lib.mapAttrs' (
    name: folder:
    lib.nameValuePair ".local/share/script-envs/${name}" { source = scriptEnv name folder; }
  ) environments;
}
