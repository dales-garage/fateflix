{
  config,
  lib,
  pkgs,
  ...
}:
let
  local = builtins.fromJSON (builtins.readFile ../../hosts/nixflix/local-services.json);
  inherit (import ../../lib/media-services.nix { inherit lib local; }) ports;
  quotas = {
    sonarr = 20;
    sonarr-4k = 10;
    radarr = 10;
    radarr-4k = 10;
  };
  instances = lib.mapAttrs (name: dailyLimit: {
    inherit dailyLimit;
    port = ports.${name};
    type = if lib.hasPrefix "sonarr" name then "sonarr" else "radarr";
  }) quotas;
  configFile = pkgs.writeText "nixflix-upgrade-search.json" (
    builtins.toJSON {
      inherit instances;
      dailyLimit = 50;
      prowlarrPort = ports.prowlarr;
      sabnzbdPort = ports.sabnzbd;
    }
  );
  credentials = config.fateflix.secrets.credentialDirectory;
  service = preview: {
    description = "${if preview then "Preview" else "Run"} paced Sonarr and Radarr upgrade searches";
    after = [
      "nixflix-nas-ready.service"
      "prowlarr.service"
      "sabnzbd.service"
    ];
    serviceConfig = {
      Type = "oneshot";
      ExecStart = "${pkgs.python3}/bin/python3 ${../../scripts/nixflix-upgrade-search.py} ${configFile} ${../downloads/usenet-policy.json}${lib.optionalString preview " --preview"}";
      LoadCredential = map (name: "${name}:${credentials}/${name}") (
        builtins.attrNames instances
        ++ [
          "prowlarr"
          "sabnzbd"
        ]
      );
      StateDirectory = "nixflix-upgrade-search";
      StateDirectoryMode = "0700";
      UMask = "0077";
      User = "nixflix-upgrade-search";
      Group = "nixflix-upgrade-search";
      ProtectSystem = "strict";
      ProtectHome = true;
      NoNewPrivileges = true;
      RestrictAddressFamilies = [ "AF_INET" ];
      IPAddressAllow = [ "127.0.0.1" ];
      IPAddressDeny = [ "any" ];
      TimeoutStartSec = "4m";
    };
  };
in
{
  config = lib.mkIf (config.fateflix.host.role == "production") {
    users.groups.nixflix-upgrade-search = { };
    users.users.nixflix-upgrade-search = {
      isSystemUser = true;
      group = "nixflix-upgrade-search";
    };
    systemd.services.nixflix-upgrade-search = service false;
    systemd.services.nixflix-upgrade-preview = service true;
    systemd.timers.nixflix-upgrade-search = {
      description = "Look for one eligible media upgrade every 20 minutes";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnCalendar = "*-*-* *:00/20:00";
        AccuracySec = "1m";
        Persistent = false;
      };
    };
  };
}
