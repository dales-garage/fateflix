# Recyclarr 9 starts a short-lived local server and discovers its own YAML.
# Run after the NixOS secret substitution and the host's profile adjustments.
{ config, lib, ... }:
let
  cfg = config.services.recyclarr;
in
{
  config = lib.mkIf (cfg.enable && lib.versionAtLeast cfg.package.version "9") {
    systemd.services.recyclarr = {
      preStart = lib.mkOrder 1600 ''
        install -m 0600 /var/lib/recyclarr/config.yml /var/lib/recyclarr/recyclarr.yml
      '';
      serviceConfig.ExecStart = lib.mkForce "${lib.getExe cfg.package} ${cfg.command}";
    };
  };
}
