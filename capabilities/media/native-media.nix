{
  config,
  inputs,
  lib,
  ...
}:
let
  local = builtins.fromJSON (builtins.readFile ../../hosts/nixflix/local-services.json);
  mediaServices = import ../../lib/media-services.nix { inherit lib local; };
in
{
  # Use the module that matches the media package's session handling.
  disabledModules = [ "services/misc/autobrr.nix" ];
  imports = [ "${inputs.nixpkgs-media}/nixos/modules/services/misc/autobrr.nix" ];

  services.autobrr = {
    enable = config.fateflix.host.role == "production";
    settings = {
      host = "127.0.0.1";
      checkForUpdates = false;
    };
  };

  services.bazarr = {
    enable = true;
    group = "media";
    dataDir = "/var/lib/bazarr";
    listenPort = mediaServices.ports.bazarr;
  };
  # NixOS's Bazarr module is single-instance; use its pinned package for 4K too.
  users.users.bazarr-4k = {
    isSystemUser = true;
    group = "media";
  };
  systemd.services.bazarr-4k = {
    description = "Bazarr subtitles for the 4K Arr pair";
    after = [ "network.target" ];
    serviceConfig = {
      User = "bazarr-4k";
      Group = "media";
      ExecStart = "${config.services.bazarr.package}/bin/bazarr --config /var/lib/bazarr-4k --port ${toString mediaServices.ports.bazarr-4k} --no-update True";
      Restart = "on-failure";
      KillSignal = "SIGINT";
      SuccessExitStatus = "0 156";
    };
  };
  services.tautulli = {
    enable = true;
    user = "tautulli";
    group = "media";
    dataDir = "/var/lib/tautulli";
    configFile = "/var/lib/tautulli/config.ini";
    port = mediaServices.ports.tautulli;
  };
  users.users.tautulli = {
    isSystemUser = true;
    group = "media";
  };
  services.audiobookshelf = {
    enable = true;
    group = "media";
    host = if (config.fateflix.host.role == "production") then "0.0.0.0" else "127.0.0.1";
    port = mediaServices.ports.audiobookshelf;
  };
  systemd.services.audiobookshelf.serviceConfig = {
    BindReadOnlyPaths = [
      "${config.nixflix.mediaDir}/audiobooks:/audiobooks"
      "${config.nixflix.mediaDir}/ebooks:/ebooks"
    ];
    BindPaths = [
      "${config.nixflix.mediaDir}/podcasts:/podcasts"
      "/var/lib/audiobookshelf/metadata:/metadata"
      "/var/lib/audiobookshelf/config:/config"
    ];
  };
  services.readarr = {
    enable = true;
    group = "media";
    dataDir = "/var/lib/readarr";
  };
  services.whisparr = {
    enable = true;
    group = "media";
    dataDir =
      if config.fateflix.media.whisparrEros then "/var/lib/whisparr-eros" else "/var/lib/whisparr";
  };
}
