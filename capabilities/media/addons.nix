{
  config,
  lib,
  options,
  pkgs,
  utils,
  ...
}:
let
  cfg = config.fateflix.mediaApps;
  production = config.fateflix.host.role == "production";
  local = builtins.fromJSON (builtins.readFile ../../hosts/nixflix/local-services.json);
  # Keep release tags for reviewers. Podman runs the immutable reference only.
  pins = builtins.fromJSON (builtins.readFile ../../hosts/nixflix/containers.json);
  images = lib.mapAttrs (
    _: pin:
    let
      parts = builtins.match "([^:]+):[^@]+(@sha256:[a-f0-9]{64})" pin;
    in
    builtins.concatStringsSep "" parts
  ) pins;
  ports = local.services;
  zone = "America/Chicago";
  secretState = "/var/lib/nixflix-media-app-secrets";
  prepare = "${pkgs.python3}/bin/python3 ${../../scripts/prepare-media-app.py}";
  stagingSlice = "nixflix-staging.slice";
  nas = "${utils.escapeSystemdPath config.fateflix.storage.root}.mount";
  prerequisites = [ "nixflix-nas-ready.service" ];
  readersRunning = "!/var/lib/nixflix-gitops/holds/all";
  komgaSeries = "/var/lib/nixflix-komga-pilot/series";
  kometaState = "/var/lib/kometa";
  tmdbKey = "${config.fateflix.secrets.credentialDirectory}/kometa-tmdb";
  ryotTmdbToken = "${config.fateflix.secrets.credentialDirectory}/ryot-tmdb";
  tracearrAlertsConfig = "${secretState}/tracearr-alerts.json";
  ready = name: "nixflix-${name}-credentials.service";
  credentialsUnit = name: {
    description = "Prepare private ${name} credentials";
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      StateDirectory = "nixflix-media-app-secrets";
      StateDirectoryMode = "0700";
      RuntimeDirectory = "nixflix-${name}";
      RuntimeDirectoryMode = "0700";
      UMask = "0077";
      ExecStart =
        "${prepare} ${name} ${secretState} /run/nixflix-${name}"
        + lib.optionalString (name == "ryot") " --tmdb-access-token ${ryotTmdbToken}";
      ProtectSystem = "strict";
      ProtectHome = true;
      PrivateTmp = true;
      NoNewPrivileges = true;
    };
  };
  cgroup = "--cgroup-parent=${stagingSlice}";
  container = name: stack: {
    autoStart = false;
    containerConfig = {
      ContainerName = name;
      Image = images.${name};
      Network = [ "nixflix-${stack}.network" ];
      Environment.TZ = zone;
      CgroupsMode = "enabled";
      PodmanArgs = [ cgroup ];
    };
    serviceConfig = {
      Slice = stagingSlice;
      RestartSec = "5s";
      TimeoutStartSec = "300s";
    };
  };
  stackService = name: stack: dependencies: {
    unitConfig = {
      Requires = [ (ready stack) ] ++ map (dependency: "podman-${dependency}.service") dependencies;
      After = [ (ready stack) ] ++ map (dependency: "podman-${dependency}.service") dependencies;
    };
    containerConfig.EnvironmentFile = [ "/run/nixflix-${stack}/${name}.env" ];
  };
  database =
    name: path:
    lib.recursiveUpdate (container "${name}-db" name) (
      lib.recursiveUpdate (stackService "${name}-db" name [ ]) {
        containerConfig = {
          Environment = {
            POSTGRES_DB = name;
            POSTGRES_USER = name;
          };
          Volume = [ "nixflix-${name}-db.volume:${path}" ];
          HealthCmd = "pg_isready -h 127.0.0.1 -U ${name} -d ${name}";
          HealthInterval = "5s";
          HealthRetries = 12;
          HealthOnFailure = "kill";
          Notify = "healthy";
        };
      }
    );
in
{
  options.fateflix.mediaApps =
    lib.genAttrs
      (
        [ "kometa" ]
        ++ [
          "kavita"
          "komga"
          "tracearr"
          "ryot"
        ]
      )
      (name: {
        enable = lib.mkEnableOption "${name} on Nixflix" // {
          default = production;
        };
      })
    // {
      comicRoot = lib.mkOption {
        type = lib.types.strMatching "/.*";
        default = "${config.nixflix.mediaDir}/comics";
        description = "Root of the Mylar comic library exposed read-only to Kavita.";
      };
    };

  config = lib.mkMerge [
    (lib.mkIf production {
      # The local Quadlet owns the optional pilot's mounts, port and startup.
      # The image override cannot start a pilot without its local base file.
      environment.etc."containers/systemd/seerrng-pilot.container.d/90-image.conf".text = ''
        [Container]
        Image=${images.seerrng-pilot}
      '';
      # NixOS skips generator-owned units when comparing configurations.
      # An ordinary unit can reconcile the pilot after the generator reloads.
      systemd.services.nixflix-seerrng-image = {
        description = "Apply the reviewed image to an active SeerrNG pilot";
        wantedBy = [ "multi-user.target" ];
        after = [ "seerrng-pilot.service" ];
        unitConfig.ConditionPathExists = [
          "/etc/containers/systemd/seerrng-pilot.container"
          readersRunning
        ];
        restartTriggers = [ images.seerrng-pilot ];
        serviceConfig = {
          Type = "oneshot";
          RemainAfterExit = true;
          TimeoutStartSec = "30s";
        };
        path = [
          pkgs.systemd
          config.virtualisation.podman.package
        ];
        script = ''
          if systemctl is-active --quiet seerrng-pilot.service; then
            running=$(podman container inspect --format '{{.ImageName}}' seerrng-pilot)
            if [ "$running" != ${lib.escapeShellArg images.seerrng-pilot} ]; then
              systemctl --no-block try-restart seerrng-pilot.service
            fi
          fi
        '';
      };
    })

    (lib.mkIf cfg.kavita.enable {
      services.kavita = {
        enable = true;
        settings = {
          Port = ports.kavita;
          IpAddresses = "127.0.0.1";
        };
      }
      // (
        if options.services.kavita ? credentials then
          { credentials.token_key = "${secretState}/kavita-token"; }
        else
          { tokenKeyFile = "${secretState}/kavita-token"; }
      );
      systemd.services.nixflix-kavita-credentials = credentialsUnit "kavita";
      systemd.services.nixflix-nas-ready.wants = [ "kavita.service" ];
      systemd.services.kavita = {
        requires = prerequisites ++ [ (ready "kavita") ];
        after = prerequisites ++ [ (ready "kavita") ];
        bindsTo = [ nas ];
        unitConfig.ConditionPathExists = readersRunning;
        serviceConfig = {
          Slice = stagingSlice;
          ProtectSystem = "strict";
          ProtectHome = true;
          PrivateTmp = true;
          NoNewPrivileges = true;
          ReadWritePaths = [ config.services.kavita.dataDir ];
          BindReadOnlyPaths = [
            "${config.nixflix.mediaDir}/ebooks:/library/ebooks"
            "-${cfg.comicRoot}:/library/comics"
          ];
        };
      };
    })

    (lib.mkIf cfg.komga.enable {
      services.komga = {
        enable = true;
        settings.server = {
          address = "127.0.0.1";
          port = ports.komga;
        };
      };
      systemd.tmpfiles.rules = [ "d /var/lib/nixflix-komga-pilot 0750 root root -" ];
      systemd.services.nixflix-nas-ready.wants = [ "komga.service" ];
      systemd.services.komga = {
        requires = prerequisites;
        after = prerequisites;
        bindsTo = [ nas ];
        unitConfig = {
          ConditionPathExists = readersRunning;
          ConditionPathIsDirectory = komgaSeries;
        };
        serviceConfig = {
          Slice = stagingSlice;
          BindReadOnlyPaths = [ "${komgaSeries}:/library/comics" ];
          ProtectSystem = lib.mkForce "strict";
        };
      };
    })

    (lib.mkIf cfg.tracearr.enable {
      virtualisation.quadlet.networks.nixflix-tracearr.networkConfig.Driver = "bridge";
      virtualisation.quadlet.volumes = lib.genAttrs [
        "nixflix-tracearr-db"
        "nixflix-tracearr-redis"
        "nixflix-tracearr-backups"
        "nixflix-tracearr-images"
      ] (_: { });
      systemd.services.nixflix-tracearr-credentials = credentialsUnit "tracearr";
      virtualisation.quadlet.containers = {
        podman-tracearr-alerts = lib.mkIf config.nixflix.notifiarr.enable (
          lib.recursiveUpdate (container "tracearr" "tracearr") {
            autoStart = true;
            unitConfig.ConditionPathExists = [
              tracearrAlertsConfig
              config.nixflix.notifiarr.apiKeyFile
            ];
            serviceConfig = {
              LoadCredential = "notifiarr-api-key:${config.nixflix.notifiarr.apiKeyFile}";
              Restart = "on-failure";
            };
            containerConfig = {
              ContainerName = "tracearr-alerts";
              Entrypoint = "/usr/local/bin/node";
              Exec = "/tracearr-alert-relay.mjs";
              User = "0";
              DropCapability = [ "ALL" ];
              ReadOnly = true;
              NoNewPrivileges = true;
              HealthCmd = "none";
              Volume = [
                "${../../scripts/tracearr-alert-relay.mjs}:/tracearr-alert-relay.mjs:ro"
                "${tracearrAlertsConfig}:/run/tracearr-alerts/config.json:ro"
                "%d/notifiarr-api-key:/run/tracearr-alerts/notifiarr-api-key:ro"
              ];
            };
          }
        );
        podman-tracearr-db = lib.recursiveUpdate (database "tracearr" "/home/postgres/pgdata/data") {
          containerConfig = {
            Exec = "postgres -c timescaledb.license=timescale -c timescaledb.max_tuples_decompressed_per_dml_transaction=100000 -c max_locks_per_transaction=4096 -c timescaledb.telemetry_level=off -c max_connections=150";
            PodmanArgs = [
              cgroup
              "--shm-size=512m"
              "--ulimit=nofile=65536:65536"
            ];
          };
        };
        podman-tracearr-redis = lib.recursiveUpdate (container "tracearr-redis" "tracearr") {
          containerConfig = {
            Exec = "redis-server --appendonly yes";
            Volume = [ "nixflix-tracearr-redis.volume:/data" ];
            HealthCmd = "redis-cli ping";
            HealthInterval = "5s";
            HealthRetries = 12;
            HealthOnFailure = "kill";
            Notify = "healthy";
          };
        };
        podman-tracearr = lib.recursiveUpdate (container "tracearr" "tracearr") (
          lib.recursiveUpdate
            (stackService "tracearr" "tracearr" [
              "tracearr-db"
              "tracearr-redis"
            ])
            {
              autoStart = true;
              containerConfig = {
                Environment = {
                  NODE_ENV = "production";
                  HOST = "0.0.0.0";
                  REDIS_URL = "redis://tracearr-redis:6379";
                  TRUST_PROXY = "true";
                };
                PublishPort = [ "127.0.0.1:${toString ports.tracearr}:3000" ];
                Volume = [
                  "nixflix-tracearr-backups.volume:/data/backup"
                  "nixflix-tracearr-images.volume:/data/tracearr/image-cache"
                ];
              };
            }
        );
      };
    })

    (lib.mkIf cfg.ryot.enable {
      virtualisation.quadlet.networks.nixflix-ryot.networkConfig.Driver = "bridge";
      virtualisation.quadlet.volumes.nixflix-ryot-db = { };
      systemd.services.nixflix-ryot-credentials = credentialsUnit "ryot";
      virtualisation.quadlet.containers = {
        podman-ryot-db = database "ryot" "/var/lib/postgresql";
        podman-ryot = lib.recursiveUpdate (container "ryot" "ryot") (
          lib.recursiveUpdate (stackService "ryot" "ryot" [ "ryot-db" ]) {
            autoStart = true;
            containerConfig = {
              Environment = {
                DISABLE_TELEMETRY = "true";
                FRONTEND_URL = "https://ryot.${local.domain}";
              };
              PublishPort = [ "127.0.0.1:${toString ports.ryot}:8000" ];
            };
          }
        );
      };
    })

    (lib.mkIf cfg.kometa.enable {
      systemd.tmpfiles.rules = [ "d ${kometaState} 0700 root root -" ];
      virtualisation.quadlet.containers.podman-kometa = {
        autoStart = false;
        unitConfig = {
          Wants = [ "network-online.target" ];
          After = [
            "network-online.target"
            "plex.service"
          ];
          ConditionPathExists = [
            "${kometaState}/libraries.json"
            tmdbKey
            "/var/lib/plex/Plex Media Server/Preferences.xml"
          ];
        };
        containerConfig = {
          ContainerName = "kometa";
          Image = images.kometa;
          Exec = "--run";
          Environment.TZ = zone;
          Volume = [
            "${kometaState}:/config"
            "/run/nixflix-kometa/config.yml:/config/config.yml"
          ];
          CgroupsMode = "enabled";
          PodmanArgs = [ cgroup ];
        };
        serviceConfig = {
          Type = "oneshot";
          RemainAfterExit = false;
          Restart = "no";
          Slice = stagingSlice;
          RuntimeDirectory = "nixflix-kometa";
          RuntimeDirectoryMode = "0700";
          UMask = "0077";
          TimeoutStartSec = "2h";
          ExecStartPre =
            "${prepare} kometa ${kometaState} /run/nixflix-kometa "
            + ''--plex-preferences "/var/lib/plex/Plex Media Server/Preferences.xml" ''
            + "--plex-url http://${local.address}:${toString ports.plex} "
            + "--tmdb-key ${tmdbKey}"
            + lib.optionalString config.nixflix.notifiarr.enable " --notifiarr-key ${config.nixflix.notifiarr.apiKeyFile}";
        };
      };
      systemd.timers.podman-kometa = {
        description = "Refresh Plex collections and resolution overlays";
        wantedBy = [ "timers.target" ];
        unitConfig.ConditionPathExists = "${kometaState}/schedule-enabled";
        timerConfig = {
          OnCalendar = "*-*-* 04:30:00 ${zone}";
          Persistent = false;
        };
      };
    })
  ];
}
