{
  fetchurl,
  fetchPnpmDeps,
  homepage-dashboard,
  pnpm_10,
  runCommand,
  pin,
  # The updater probes the dependency derivation before a new hash exists.
  pnpmHash ? null,
}:
let
  deps = builtins.fromJSON (builtins.readFile ./homepage-deps.json);
  archive = fetchurl {
    inherit (pin) url;
    hash = pin.hash or pin.sha256;
  };
in
assert
  pin.url == "https://github.com/gethomepage/homepage/archive/refs/tags/v${pin.version}.tar.gz";
assert pnpmHash != null || deps.version == pin.version;
# Keep Nixpkgs' Next.js cache patches and service-compatible homepage wrapper.
homepage-dashboard.overrideAttrs (
  final: old: {
    inherit (pin) version;
    # Match fetchFromGitHub's normalized tree. Unpacking the raw tarball inside
    # fetchPnpmDeps would change SOURCE_DATE_EPOCH and its store archive hash.
    src = runCommand "source" { } ''
      mkdir "$out"
      tar -xzf ${archive} --strip-components=1 -C "$out"
    '';
    pnpmDeps = fetchPnpmDeps {
      inherit (final) pname version src;
      pnpm = pnpm_10;
      fetcherVersion = 3;
      hash = if pnpmHash == null then deps.pnpmHash else pnpmHash;
    };
    env = old.env // {
      NEXT_TELEMETRY_DISABLED = "1";
      NEXT_PUBLIC_VERSION = "v${pin.version}";
    };
  }
)
