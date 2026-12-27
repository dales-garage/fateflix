{
  config,
  inputs,
  fateflixPackagePolicy,
  lib,
  pkgs,
  ...
}:
let
  # Keep the operating-system modules on 26.05. The separate, locked package
  # set carries application releases that have not reached that channel yet.
  packageOptions = {
    inherit (pkgs.stdenv.hostPlatform) system;
    config = (import ../../lib/package-policy.nix { inherit lib; }).nixpkgsConfig fateflixPackagePolicy;
  };
  channel = import inputs.nixpkgs packageOptions;
  media = import inputs.nixpkgs-media packageOptions;
  direct = import ../../pkgs/direct-media { inherit pkgs channel media; };
  arr = import ../../lib/arr-packages.nix { inherit pkgs media channel; };
in
{
  imports = [ ../../pkgs/direct-media/recyclarr-service.nix ];
  options.fateflix.media.whisparrEros = lib.mkOption {
    type = lib.types.bool;
    default = config.fateflix.host.role == "production";
    defaultText = lib.literalExpression ''config.fateflix.host.role == "production"'';
    description = "Use Whisparr Eros with a migrated v3 library.";
  };
  config = {
    systemd.services.whisparr.unitConfig.ConditionPathExists = lib.mkIf (
      config.fateflix.media.whisparrEros && config.fateflix.host.role == "production"
    ) (lib.mkBefore [ "${config.services.whisparr.dataDir}/.eros-migration-verified" ]);
    nixflix = {
      prowlarr.package = arr.prowlarr;
      radarr.package = arr.radarr;
      radarr-4k.package = arr.radarr;
      lidarr.package = arr.lidarr;
      # NixFlix owns sabnzbd.service. The media recipe includes a backport
      # missing from the channel's 5.2.0 build (GHSA-xjqv-pjjv-q6xg).
      usenetClients.sabnzbd.package = media.sabnzbd;
    };
    boot.kernelPackages = media.linuxPackages_6_18;
    # The NixOS Komga module runs pkgs.komga directly and has no package option.
    # Use the cached channel release while retaining the module's entire unit.
    nixpkgs.overlays = [ (_final: _prev: { inherit (channel) komga; }) ];
    services = {
      autobrr.package = media.autobrr;
      kavita.package = direct.kavita;
      homepage-dashboard.package = direct.homepage;
      recyclarr.package = direct.recyclarr;
      # Bazarr 1.6.2 explicitly supports Python through 3.13, while this package
      # set defaults to 3.14. Track current patches of the supported interpreter.
      bazarr.package = media.bazarr.override { python3Packages = media.python313Packages; };
      tautulli.package = direct.tautulli;
      audiobookshelf.package = media.audiobookshelf;
      plex.package = import ../../pkgs/plex-pass { pkgs = media; };
      whisparr.package =
        if config.fateflix.media.whisparrEros then
          arr.whisparrEros
        else
          pkgs.callPackage ../../pkgs/whisparr { };
      # 3.5.1 updates the bundled Node runtime requirement without changing the
      # dependency lock. Use the fresh package set's patched Node 22 runtime.
      seerr.package =
        if lib.versionAtLeast media.seerr.version "3.5.1" then
          media.seerr
        else
          media.seerr.overrideAttrs {
            version = "3.5.1";
            src = media.fetchFromGitHub {
              owner = "seerr-team";
              repo = "seerr";
              tag = "v3.5.1";
              hash = "sha256-qbKHypQy1laLRqC2BAfM4AAQsxfjY/kXTHTCiF3tDxA=";
            };
          };
    };
  };
}
