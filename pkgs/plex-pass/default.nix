{ pkgs }:
let
  release = builtins.fromJSON (builtins.readFile ./sources.json);
  source = release.sources.${pkgs.stdenv.hostPlatform.system};
in
pkgs.plex.override {
  plexRaw = pkgs.plexRaw.overrideAttrs (_: {
    inherit (release) version;
    src = pkgs.fetchurl source;
  });
}
