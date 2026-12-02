{
  config,
  lib,
  pkgs,
  ...
}:
let
  local = builtins.fromJSON (builtins.readFile ../../hosts/nixflix/local-services.json);
  images = builtins.fromJSON (builtins.readFile ../../hosts/nixflix/containers.json);
  port = toString local.services.shelfarr;
  production = config.fateflix.host.role == "production";
  libraryAccess = lib.optionalString (!production) ":ro";
in
{
  fateflix.containers.shelfarr = {
    image = images.shelfarr;
    environment = {
      PUID = "1100";
      PGID = "169";
      TZ = "America/Chicago";
      SOLID_QUEUE_IN_PUMA = "1";
      HTTP_PORT = if production then "8080" else port;
    };
    ports = lib.optional production "127.0.0.1:${port}:8080";
    volumes = [
      "/var/lib/shelfarr:/rails/storage"
      "${config.nixflix.mediaDir}/audiobooks:/audiobooks${libraryAccess}"
      "${config.nixflix.mediaDir}/ebooks:/ebooks${libraryAccess}"
      "${config.nixflix.downloadsDir}/shelfarr:/data/usenet/shelfarr:ro"
    ];
    extraOptions = [
      (
        if production then
          "--network=slirp4netns:allow_host_loopback=true"
        else
          "--network=ns:/run/netns/nixflix-staging"
      )
      "--cgroup-parent=nixflix-staging.slice"
    ];
  };
  systemd.services.podman-shelfarr = lib.mkIf production {
    path = [ pkgs.slirp4netns ];
    conflicts = [ "shelfarr-bootstrap.service" ];
    after = [ "shelfarr-bootstrap.service" ];
  };
  systemd.tmpfiles.rules = [ "d /var/lib/shelfarr 0700 media-container media -" ];
}
