{
  pkgs,
  host,
  staging,
  legacyApp,
}:
let
  cfg = host.config;
  pins = builtins.fromJSON (builtins.readFile ../../pkgs/direct-media/.tack/pins.lock.json);
  roles = [
    cfg
    staging.config
  ];
  customTimeServers =
    (host.extendModules {
      modules = [ { networking.timeServers = pkgs.lib.mkForce [ "time.example.invalid" ]; } ];
    }).config.services.chrony.servers;
  customChronyServers =
    (host.extendModules { modules = [ { services.chrony.servers = [ "chrony.example.invalid" ]; } ]; })
    .config.services.chrony.servers;
  chronyConfig =
    role:
    let
      command = role.systemd.services.chronyd.serviceConfig.ExecStart;
    in
    # Regex captures lose string context; retain the generated config dependency
    # so a sandboxed check builds the file before parsing it.
    pkgs.lib.strings.addContextFrom command (
      builtins.head (builtins.match ".* -f ([^ ]+)( .*)?" command)
    );
  disabled =
    (host.extendModules {
      modules = [ { fateflix.playback.acceleration = pkgs.lib.mkForce "software"; } ];
    }).config;
  sab = cfg.nixflix.usenetClients.sabnzbd.settings.misc;
  healthHttpChecks = builtins.filter (
    check: pkgs.lib.hasPrefix "http://127.0.0.1:9199/" check.check
  ) cfg.nixflix.notifiarr.settings.service;
  # Match actual upstream unit names, not a parallel spelling of those names.
  setupUnits = [
    "sonarr-metadata"
    "sonarr-4k-metadata"
    "radarr-metadata"
    "radarr-4k-metadata"
    "lidarr-metadata"
    "prowlarr-indexer-proxies"
  ];
in
# Xen's host clock is only an initial source: keep one continuously running,
# slew-only guest client in both roles. Exercise the native server override too.
assert builtins.all (
  role:
  role.services.chrony.enable
  && !role.services.ntp.enable
  && !role.services.timesyncd.enable
  && !role.services.chrony.makestep.enable
  && !role.services.chrony.initstepslew.enabled
  && !role.services.chrony.enableRTCTrimming
  && role.services.chrony.extraFlags == [ ]
  && role.services.chrony.extraConfig == "leapsecmode slew\n"
  && role.services.chrony.servers == role.networking.timeServers
  && role.services.chrony.servers != [ ]
  && role.services.chrony.dispatcherScript
  && role.systemd.services.chronyd.enable
  && builtins.elem "multi-user.target" role.systemd.services.chronyd.wantedBy
) roles;
assert customTimeServers == [ "time.example.invalid" ];
assert customChronyServers == [ "chrony.example.invalid" ];
# Restored-state setup is disabled in both appliance roles; production's
# deliberate download-policy reconciliation remains a separate service.
assert builtins.all
  (
    role:
    builtins.all (
      name: !role.systemd.services.${name}.enable && !role.systemd.units."${name}.service".enable
    ) setupUnits
  )
  [
    cfg
    staging.config
  ];
assert cfg.systemd.services.fateflix-download-policy.enable;
assert cfg.systemd.services.fateflix-download-policy.serviceConfig.ProtectSystem == "strict";
assert
  cfg.systemd.services.fateflix-download-policy.serviceConfig.ReadWritePaths
  == [ "-/var/lib/prowlarr" ];
assert
  cfg.systemd.services.fateflix-download-policy.serviceConfig.ReadOnlyPaths
  == [ "-/var/lib/prowlarr/prowlarr.db" ];
assert !(staging.config.systemd.services ? fateflix-download-policy);
# Exercise the executables selected by the running units in both roles.
assert builtins.all (
  role:
  let
    downloader = role.nixflix.usenetClients.sabnzbd.package;
    profiles = role.services.recyclarr.package;
  in
  pkgs.lib.versionAtLeast downloader.version "5.2.0"
  && pkgs.lib.hasPrefix "${pkgs.lib.getExe downloader} -f " role.systemd.services.sabnzbd.serviceConfig.ExecStart
  && profiles.version == pins.recyclarr.version
  && role.nixflix.radarr.package.version == pins.radarr.version
  && role.nixflix.radarr-4k.package == role.nixflix.radarr.package
  && role.services.tautulli.package.version == pins.tautulli.version
  && role.services.kavita.package.version == pins.kavita.version
  && role.services.homepage-dashboard.package.version == pins.homepage.version
  && pkgs.lib.hasInfix "recyclarr/recyclarr.yml" role.systemd.services.recyclarr.preStart
  && role.systemd.services.recyclarr.serviceConfig.ExecStart == "${pkgs.lib.getExe profiles} sync"
) roles;
assert host.pkgs.komga.version == pkgs.komga.version;
assert cfg.systemd.services.komga.serviceConfig.ExecStart == pkgs.lib.getExe host.pkgs.komga;
assert builtins.all
  (
    name:
    cfg.systemd.services.${name}.serviceConfig.ExecStart == pkgs.lib.getExe cfg.services.${name}.package
  )
  [
    "kavita"
    "homepage-dashboard"
  ];
assert sab.download_free == "500G" && sab.complete_free == "500G";
assert sab.fulldisk_autoresume == 0;
assert
  !(builtins.elem "readarr"
    (builtins.fromJSON cfg.environment.etc."nixflix/operations.json".text).services
  );
assert cfg.fateflix.storage.capacity.nas.warning == 1099511627776;
assert cfg.fateflix.storage.capacity.nas.critical == 536870912000;
assert cfg.fateflix.storage.capacity.root.warning == 21474836480;
assert cfg.fateflix.storage.capacity.root.critical == 10737418240;
assert cfg.systemd.timers.notifiarr-connections.timerConfig.OnUnitInactiveSec == "5m";
assert cfg.systemd.services.notifiarr-connections.serviceConfig.TimeoutStartSec == 240;
assert
  cfg.systemd.services.nixflix-health.serviceConfig.TimeoutStartSec
  >= cfg.systemd.services.notifiarr-connections.serviceConfig.TimeoutStartSec
  + cfg.systemd.services.notifiarr-connections.serviceConfig.TimeoutStopSec
  + 120
  + 60;
assert !(cfg.systemd.services.notifiarr-connections.serviceConfig ? Restart);
assert cfg.systemd.services.nixflix-capacity-probe.serviceConfig.TimeoutStartSec == 45;
assert cfg.systemd.services.nixflix-capacity-probe.serviceConfig.ProtectSystem == "strict";
assert cfg.systemd.services.nixflix-nas-ready.serviceConfig.TimeoutStartSec == 10;
assert cfg.systemd.services.nixflix-playback.serviceConfig.TimeoutStartSec == 210;
assert pkgs.lib.hasInfix "/var/lib/nixflix-secrets/current/mylar-comicvine"
  cfg.systemd.services.podman-mylar3.preStart;
assert
  !(pkgs.lib.hasInfix "configure-mylar-comicvine.py" staging.config.systemd.services.podman-mylar3.preStart);
assert pkgs.lib.hasInfix "enabled" cfg.systemd.services.podman-stash.preStart;
assert pkgs.lib.hasInfix "/usr/bin/ffmpeg /usr/bin/ffprobe disabled"
  disabled.systemd.services.podman-stash.preStart;
assert disabled.services.plex.accelerationDevices == [ ];
assert !(staging.config.fateflix.containers ? apprise);
assert builtins.all
  (
    name:
    builtins.elem "--network=ns:/run/netns/nixflix-staging"
      staging.config.virtualisation.quadlet.containers."podman-${name}".containerConfig.PodmanArgs
  )
  [
    "mylar3"
    "shelfarr"
    "stash"
  ];
assert builtins.elem "${staging.config.fateflix.storage.root}:/data:ro"
  staging.config.virtualisation.quadlet.containers.podman-mylar3.containerConfig.Volume;
assert builtins.elem "--device=/dev/dri:/dev/dri"
  cfg.virtualisation.quadlet.containers.podman-stash.containerConfig.PodmanArgs;
assert builtins.elem "/nix/store:/nix/store:ro"
  cfg.virtualisation.quadlet.containers.podman-stash.containerConfig.Volume;
assert
  !(
    disabled.virtualisation.quadlet.containers.podman-stash.containerConfig.Environment
      ? LIBVA_DRIVER_NAME
  );
assert
  !(builtins.elem "--device=/dev/dri:/dev/dri" disabled.virtualisation.quadlet.containers.podman-stash.containerConfig.PodmanArgs);
assert
  !(builtins.elem "/nix/store:/nix/store:ro" disabled.virtualisation.quadlet.containers.podman-stash.containerConfig.Volume);
assert builtins.all (check: check.type == "http" && check.expect == "200") healthHttpChecks;
assert
  builtins.sort builtins.lessThan (map (check: check.check) healthHttpChecks) == [
    "http://127.0.0.1:9199/advisory/capacity-critical"
    "http://127.0.0.1:9199/advisory/capacity-warning"
    "http://127.0.0.1:9199/health/platform"
    "http://127.0.0.1:9199/health/tracearr-alert-relay"
  ];
pkgs.runCommand "operations-eval" { } ''
  ${pkgs.lib.concatMapStringsSep "\n" (role: ''
    # -p parses and prints only; it never runs a time daemon or sets the clock.
    ${role.services.chrony.package}/bin/chronyd -p -f ${chronyConfig role} > chrony.conf
    grep -Fx 'leapsecmode slew' chrony.conf
    if grep -Ei '^[[:space:]]*(makestep|initstepslew|rtcfile|rtcautotrim)[[:space:]]' chrony.conf; then
      echo 'Unexpected clock-step or RTC-trimming configuration' >&2
      exit 1
    fi
  '') roles}
  # Exercise the packaged archive entry point without invoking any operation.
  ${legacyApp.program} --help > /dev/null
  ${legacyApp.program} > /dev/null
  ${pkgs.lib.concatMapStringsSep "\n"
    (
      role:
      pkgs.lib.concatMapStringsSep "\n" (name: ''
        test "$(readlink ${role.systemd.units."${name}.service".unit}/${name}.service)" = /dev/null
      '') setupUnits
    )
    [
      cfg
      staging.config
    ]
  }
  touch $out
''
