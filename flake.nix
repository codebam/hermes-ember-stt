{
  description = "Hermes Agent transcription provider plugin for OpenRouter Muse Ember 1.1";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  };

  outputs =
    { self, nixpkgs }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
        "x86_64-darwin"
        "aarch64-darwin"
      ];
      forAllSystems = nixpkgs.lib.genAttrs systems;
      mkPlugin =
        pkgs:
        pkgs.runCommand "hermes-ember-stt" { } ''
          mkdir -p $out
          cp ${./plugin.yaml} $out/plugin.yaml
          cp ${./__init__.py} $out/__init__.py
        '';
    in
    {
      packages = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
        in
        {
          default = mkPlugin pkgs;
          hermes-ember-stt = mkPlugin pkgs;
        }
      );

      checks = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
        in
        {
          syntax = pkgs.runCommand "hermes-ember-stt-syntax" { } ''
            ${pkgs.python3}/bin/python3 -m py_compile ${./__init__.py}
            test -f ${self.packages.${system}.default}/plugin.yaml
            test -f ${self.packages.${system}.default}/__init__.py
            touch $out
          '';
        }
      );

      formatter = forAllSystems (system: nixpkgs.legacyPackages.${system}.nixfmt);
    };
}
