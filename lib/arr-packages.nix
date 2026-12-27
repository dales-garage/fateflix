# Shared by the hosts and hosted integration tests so they exercise the same apps.
{
  pkgs,
  media,
  channel,
}:
let
  # Prefer the channel build of the same release. A fresh master can otherwise
  # require bootstrapping the entire .NET SDK on every runner and on the VM.
  select =
    name: if channel.${name}.version == media.${name}.version then channel.${name} else media.${name};
  direct = import ../pkgs/direct-media { inherit pkgs channel media; };
  prowlarrRelease = builtins.fromJSON (builtins.readFile ../pkgs/prowlarr-upstream/sources.json);
in
{
  prowlarr =
    if pkgs.lib.versionAtLeast media.prowlarr.version prowlarrRelease.version then
      select "prowlarr"
    else
      media.callPackage ../pkgs/prowlarr-upstream { };
  inherit (direct) radarr;
  lidarr = select "lidarr";
  whisparrEros = channel.callPackage ../pkgs/whisparr-eros { whisparr_3 = select "whisparr_3"; };
}
