{
  config,
  lib,
  pkgs,
  ...
}:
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
  tracearrNetwork = "nixflix-tracearr-network.service";
  tracearrSeerrFirewall = pkgs.writeShellScript "nixflix-tracearr-seerr-firewall" ''
    network=$(
      ${config.virtualisation.podman.package}/bin/podman network inspect \
        --format '{{.NetworkInterface}} {{range .Subnets}}{{.Subnet}} {{.Gateway}}{{end}}' \
        systemd-nixflix-tracearr 2>/dev/null
    ) || exit 0
    read -r bridge subnet gateway <<< "$network"
    test -n "$bridge" && test -n "$subnet" && test -n "$gateway" || exit 1
    rule=(-i "$bridge" -s "$subnet" -d "$gateway" -p tcp --dport ${toString services.ports.seerr} -j nixos-fw-accept)
    firewall=${pkgs.iptables}/bin/iptables
    if "$firewall" -w -C nixos-fw "''${rule[@]}" 2>/dev/null; then
      if test "$1" = stop; then
        "$firewall" -w -D nixos-fw "''${rule[@]}"
      fi
    elif test "$1" = start; then
      "$firewall" -w -I nixos-fw "''${rule[@]}"
    fi
  '';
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
    ) lanNetworks
    + lib.optionalString config.fateflix.mediaApps.tracearr.enable (
      "\n"
      + ''
        # Firewall reloads recreate the input chain, so restore this rule too.
        ${tracearrSeerrFirewall} start
      ''
    );

    systemd.services.nixflix-tracearr-seerr-firewall =
      lib.mkIf config.fateflix.mediaApps.tracearr.enable
        {
          description = "Allow the private Tracearr bridge to reach production Seerr";
          wantedBy = [ tracearrNetwork ];
          bindsTo = [ tracearrNetwork ];
          after = [
            tracearrNetwork
            "firewall.service"
          ];
          serviceConfig = {
            Type = "oneshot";
            RemainAfterExit = true;
            ExecStart = "${tracearrSeerrFirewall} start";
            ExecStop = "${tracearrSeerrFirewall} stop";
          };
        };
  };
}
