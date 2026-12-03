{ config, lib, ... }:
let
  lanNetworks = [
    "10.69.0.0/24"
    "10.42.0.0/24"
  ];
  localServices = builtins.fromJSON (builtins.readFile ./local-services.json);
  services = import ../../lib/media-services.nix {
    inherit lib;
    local = localServices;
  };
  ports = lib.unique (
    [ 80 ]
    ++ builtins.attrValues (
      builtins.removeAttrs localServices.services ([ "shelfarr" ] ++ services.addons)
    )
  );
in
{
  config = lib.mkIf (config.fateflix.host.role == "production") {
    # Keep globally routed IPv6 closed; the initial service audience is the LAN.
    networking.firewall.allowedTCPPorts = lib.mkForce [ 22 ];
    networking.firewall.extraCommands = ''
      # Dedicated Plex remote access; router forwards WAN TCP 32400 here.
      # IPv6 remains closed; other media apps are reached through router Caddy.
      iptables -A nixos-fw -p tcp --dport 32400 -j nixos-fw-accept
    ''
    + lib.concatMapStringsSep "\n" (
      network:
      lib.concatMapStringsSep "\n" (
        port: "iptables -A nixos-fw -s ${network} -p tcp --dport ${toString port} -j nixos-fw-accept"
      ) ports
    ) lanNetworks;
  };
}
