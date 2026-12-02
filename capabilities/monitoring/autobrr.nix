{
  config,
  lib,
  pkgs,
  ...
}:
let
  metricsPort = 9074;
  healthPort = 9201;
  schedule = ./autobrr-feeds.json;
in
{
  config = lib.mkIf (config.services.autobrr.enable && config.nixflix.notifiarr.enable) {
    services.autobrr.settings = {
      metricsEnabled = true;
      metricsHost = "127.0.0.1";
      inherit metricsPort;
    };

    systemd.services.fateflix-autobrr-feed-health = {
      description = "Loopback-only autobrr feed freshness checks for Notifiarr";
      wantedBy = [ "multi-user.target" ];
      after = [ "autobrr.service" ];
      serviceConfig = {
        ExecStart = "${lib.getExe pkgs.python3} ${../../scripts/autobrr-feed-health.py} ${schedule} --port ${toString healthPort} --metrics-port ${toString metricsPort}";
        DynamicUser = true;
        Restart = "on-failure";
        ProtectSystem = "strict";
        ProtectHome = true;
        PrivateTmp = true;
        NoNewPrivileges = true;
        IPAddressDeny = "any";
        IPAddressAllow = "localhost";
      };
    };

    systemd.services.notifiarr = {
      wants = [ "fateflix-autobrr-feed-health.service" ];
      after = [ "fateflix-autobrr-feed-health.service" ];
    };

    nixflix.notifiarr.settings.service =
      map
        (
          probe:
          probe
          // {
            type = "http";
            expect = "200";
            interval = "5m";
            timeout = "10s";
          }
        )
        [
          {
            name = "autobrr";
            check = "http://127.0.0.1:${toString config.services.autobrr.settings.port}/api/healthz/readiness";
          }
          {
            name = "nixflix-advisory-autobrr-feeds";
            check = "http://127.0.0.1:${toString healthPort}/health";
          }
        ];
  };
}
