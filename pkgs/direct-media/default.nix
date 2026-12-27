{
  pkgs,
  channel,
  media,
}:
let
  lock = builtins.fromJSON (builtins.readFile ./.tack/pins.lock.json);
  pins = builtins.mapAttrs (_: pin: {
    inherit (pin) version url;
    hash = pin.sha256;
  }) (builtins.removeAttrs lock [ "$declared" ]);
in
(import ./dotnet.nix {
  inherit
    pkgs
    channel
    media
    pins
    ;
})
// {
  homepage = channel.callPackage ./homepage.nix { pin = pins.homepage; };
  # Keep the Python runtime, certificate store and disabled in-app updater.
  tautulli = media.tautulli.overridePythonAttrs (_: {
    inherit (pins.tautulli) version;
    src = media.fetchurl { inherit (pins.tautulli) url hash; };
  });
}
