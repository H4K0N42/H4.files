{ pkgs, lib, ... }:
let
  scripts = ../../../scripts;

  scriptEnv =
    name:
    let
      shell = import "${scripts}/${name}/shell.nix" { inherit pkgs; };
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
  home.file = lib.genAttrs' [ "autoclip" "clipper" "downloads" "edgewarp" "midivol" ] (
    name: lib.nameValuePair ".local/share/script-envs/${name}" { source = scriptEnv name; }
  );
}
