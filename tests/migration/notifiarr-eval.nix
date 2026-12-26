{
  pkgs,
  host,
  staging,
}:
let
  cfg = host.config;
  client = cfg.nixflix.notifiarr;
  unit = cfg.systemd.services.notifiarr;
  quadlets = cfg.virtualisation.quadlet.containers;
  pilot = "containers/systemd/seerrng-pilot.container.d/90-image.conf";
  pilotUnit = cfg.systemd.services.nixflix-seerrng-image;
  pilotImage = builtins.head pilotUnit.restartTriggers;
  addOns = [
    "kavita"
    "komga"
    "tracearr"
    "ryot"
  ];
  checkFor = name: pkgs.lib.findFirst (check: check.name == name) null client.settings.service;
in
assert client.enable;
assert cfg.fateflix.freecore.address == "10.69.0.10";
assert
  builtins.readFile cfg.environment.etc."nixflix/freecore-notifiarr.py".source
  == builtins.readFile ../../capabilities/freecore/scripts/freecore-notifier.py;
assert !(staging.config.environment.etc ? "nixflix/freecore-notifiarr.py");
assert builtins.all (check: !(pkgs.lib.hasPrefix "FreeCORE " check.name)) (
  staging.config.nixflix.notifiarr.settings.service or [ ]
);
assert !staging.config.nixflix.notifiarr.enable;
assert !(staging.config.systemd.services ? notifiarr);
assert builtins.length client.settings.sonarr == 2;
assert builtins.length client.settings.radarr == 2;
assert builtins.all (
  app:
  app.username._secret == "/var/lib/nixflix-secrets/notifiarr-${app.name}-login.json"
  && app.username.key == [ "username" ]
  && app.password._secret == app.username._secret
  && app.password.key == [ "password" ]
  && app.username.optional
  && app.password.optional
) (client.settings.sonarr ++ client.settings.radarr ++ client.settings.lidarr);
assert (checkFor "seerr").type == "http";
assert (checkFor "seerr").check == "http://127.0.0.1:5055/api/v1/status";
assert (checkFor "seerr").expect == "200";
assert (checkFor "audiobookshelf").type == "http";
assert (checkFor "audiobookshelf").check == "http://127.0.0.1:13378/ping";
assert (checkFor "audiobookshelf").expect == "200";
assert (client.settings.readarr or [ ]) == [ ];
assert (checkFor "shelfarr").check == "http://127.0.0.1:5056/up";
assert client.settings.plex.token._secret == "/var/lib/plex/Plex Media Server/Preferences.xml";
assert pkgs.lib.hasSuffix " --local-only"
  cfg.systemd.services.notifiarr-connections.serviceConfig.ExecStart;
assert pkgs.lib.hasSuffix " --plex-webhooks-only"
  cfg.systemd.services.notifiarr-plex-webhooks.serviceConfig.ExecStart;
assert cfg.systemd.timers.notifiarr-plex-webhooks.timerConfig.OnUnitInactiveSec == "5m";
assert cfg.systemd.timers.notifiarr-plex-webhooks.timerConfig.OnActiveSec == "5m";
assert cfg.systemd.services.notifiarr-plex-webhooks.wantedBy == [ ];
assert !(builtins.elem "plex.service" cfg.systemd.services.notifiarr-plex-webhooks.wants);
assert !(staging.config.systemd.services ? notifiarr-plex-webhooks);
assert unit.serviceConfig.DynamicUser;
assert unit.serviceConfig.RuntimeDirectoryMode == "0700";
assert pkgs.lib.hasPrefix "+" unit.serviceConfig.ExecStartPre;
assert cfg.systemd.services.seerr.preStart == "";
assert cfg.networking.firewall.allowedTCPPorts == [ 22 ];
assert !(builtins.elem 5454 cfg.networking.firewall.allowedTCPPorts);
assert builtins.all (
  check:
  check.type == "tcp"
  && check.interval == "1m"
  && check.timeout == "5s"
  && builtins.elem check.check [
    "10.69.0.10:443"
    "10.69.0.10:445"
  ]
) (builtins.filter (check: pkgs.lib.hasPrefix "FreeCORE " check.name) client.settings.service);
assert
  builtins.length (
    builtins.filter (check: pkgs.lib.hasPrefix "FreeCORE " check.name) client.settings.service
  ) == 2;
assert builtins.all (name: checkFor name != null) addOns;
assert (checkFor "tracearr").check == "http://127.0.0.1:3100/health";
assert
  (checkFor "tracearr-alert-relay").check == "http://127.0.0.1:9199/health/tracearr-alert-relay";
assert (checkFor "tracearr-alert-relay").expect == "200";
assert builtins.all (name: !(builtins.elem name cfg.networking.firewall.allowedTCPPorts)) [
  5000
  25600
  3100
  8001
];
assert cfg.services.kavita.settings.IpAddresses == "127.0.0.1";
assert cfg.services.komga.settings.server.address == "127.0.0.1";
assert builtins.elem "/var/lib/nixflix-komga-pilot/series:/library/comics"
  cfg.systemd.services.komga.serviceConfig.BindReadOnlyPaths;
assert !staging.config.services.kavita.enable && !staging.config.services.komga.enable;
assert !(staging.config.virtualisation.quadlet.containers ? podman-kometa);
assert !(staging.config.virtualisation.quadlet.containers ? podman-tracearr);
assert !(staging.config.virtualisation.quadlet.containers ? podman-tracearr-alerts);
assert !(staging.config.virtualisation.quadlet.containers ? podman-ryot);
assert !(staging.config.environment.etc ? ${pilot});
assert !(staging.config.systemd.services ? nixflix-seerrng-image);
assert !(cfg.systemd.services ? seerrng-pilot);
assert pilotUnit.serviceConfig.RemainAfterExit;
assert builtins.elem "multi-user.target" pilotUnit.wantedBy;
assert builtins.elem "seerrng-pilot.service" pilotUnit.after;
assert !(builtins.elem "seerrng-pilot.service" (pilotUnit.wants ++ pilotUnit.requires));
assert pkgs.lib.hasInfix "try-restart seerrng-pilot.service" pilotUnit.script;
assert pkgs.lib.hasInfix pilotImage pilotUnit.script;
assert builtins.match "ghcr[.]io/snapetech-org/seerrng@sha256:[a-f0-9]{64}" pilotImage != null;
assert cfg.environment.etc.${pilot}.text == "[Container]\nImage=${pilotImage}\n";
assert quadlets.podman-tracearr.containerConfig.PublishPort == [ "127.0.0.1:3100:3000" ];
assert quadlets.podman-ryot.containerConfig.PublishPort == [ "127.0.0.1:8001:8000" ];
assert !(quadlets.podman-tracearr-db.containerConfig ? PublishPort);
assert !(quadlets.podman-tracearr-redis.containerConfig ? PublishPort);
assert !(quadlets.podman-tracearr-alerts.containerConfig ? PublishPort);
assert quadlets.podman-tracearr-alerts.containerConfig.Network == [ "nixflix-tracearr.network" ];
assert !(quadlets.podman-ryot-db.containerConfig ? PublishPort);
assert builtins.all
  (name: builtins.match "[^:]+@sha256:[a-f0-9]{64}" quadlets.${name}.containerConfig.Image != null)
  [
    "podman-kometa"
    "podman-ryot"
    "podman-ryot-db"
    "podman-tracearr"
    "podman-tracearr-alerts"
    "podman-tracearr-db"
    "podman-tracearr-redis"
  ];
assert quadlets.podman-kometa.serviceConfig.Type == "oneshot";
assert cfg.systemd.timers.podman-kometa.timerConfig.OnCalendar == "*-*-* 04:30:00 America/Chicago";
pkgs.runCommand "notifiarr-eval" { nativeBuildInputs = [ pkgs.nodejs_24 ]; } ''
  # Exercise the actual reconciliation script without a running pilot or Podman.
  systemctl() {
    case "$*" in
      "is-active --quiet seerrng-pilot.service") test "$state" = active ;;
      "--no-block try-restart seerrng-pilot.service") echo restart >> requests ;;
      *) exit 1 ;;
    esac
  }
  podman() {
    test "$state" = active
    echo "$live"
  }
  reconcile() {
    ${pilotUnit.script}
  }
  state=inactive
  live=older
  reconcile
  state=active
  live=${pkgs.lib.escapeShellArg pilotImage}
  reconcile
  test ! -e requests
  live=older
  reconcile
  test "$(cat requests)" = restart

  mkdir -p scripts tests/migration
  cp ${../../scripts/tracearr-alert-relay.mjs} scripts/tracearr-alert-relay.mjs
  cp ${./tracearr-alert-relay.test.mjs} tests/migration/tracearr-alert-relay.test.mjs
  node --test tests/migration/tracearr-alert-relay.test.mjs
  touch "$out"
''
