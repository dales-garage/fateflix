{ config, lib, ... }:
let
  local = builtins.fromJSON (builtins.readFile ../../hosts/nixflix/local-services.json);
  services = import ../../lib/media-services.nix { inherit lib local; };
  ports = services.proxyPorts config;
  routes = lib.concatLists (
    lib.mapAttrsToList (
      name: port:
      map
        (
          hostname:
          lib.nameValuePair "http://${hostname}" {
            extraConfig =
              let
                upstream = "reverse_proxy http://127.0.0.1:${toString port}";
              in
              # Ryot validates browser actions against the HTTPS origin at the router.
              if hostname == "ryot.${local.domain}" then
                ''
                  ${upstream} {
                    trusted_proxies ${local.routerAddress}/32
                  }
                ''
              else
                upstream;
          }
        )
        (
          [
            "${name}.${local.domain}"
            name
          ]
          ++ lib.optional (builtins.elem name local.publicServices) "${
            local.publicNames.${name} or name
          }.dalebox.pw"
        )
    ) ports
  );
in
{
  nixflix.caddy = {
    enable = true;
    domain = "dalebox.pw";
    tls.enable = false;
  };
  # Router Caddy terminates HTTPS. Keep HTTP origins for local fallback and the
  # existing Seerr tunnel, with public-domain aliases restricted by the manifest.
  services.caddy.virtualHosts = lib.mkForce (
    lib.listToAttrs (
      routes
      ++ [
        (lib.nameValuePair "http://seeme.dalebox.pw" {
          extraConfig = "reverse_proxy ${services.origin "seerr"}";
        })
      ]
    )
  );
  systemd.services.caddy = lib.mkIf (config.fateflix.host.role != "production") {
    requires = [ "nixflix-staging-network.service" ];
    after = [ "nixflix-staging-network.service" ];
    serviceConfig.NetworkNamespacePath = "/run/netns/nixflix-staging";
  };
}
