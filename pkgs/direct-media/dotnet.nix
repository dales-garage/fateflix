{ channel, pins, ... }:
let
  inherit (channel) lib;
  # The release archives already contain .NET and the matching UI. The
  # Nixpkgs source builders would require new Yarn and NuGet dependency sets.
  release =
    name: attrs:
    let
      pin = pins.${name};
      fallback = channel.${name};
    in
    if channel.stdenv.hostPlatform.system != "x86_64-linux" then
      fallback
    else
      channel.stdenv.mkDerivation (
        {
          pname = name;
          inherit (pin) version;
          src = channel.fetchurl { inherit (pin) url hash; };
          nativeBuildInputs = [
            channel.autoPatchelfHook
            channel.makeWrapper
          ];
          buildInputs = [
            channel.stdenv.cc.cc.lib
            channel.lttng-ust_2_12
          ];
          dontBuild = true;
          # Preserve the managed ReadyToRun assemblies and single-file bundles.
          dontStrip = true;
          meta = {
            inherit (fallback.meta)
              description
              homepage
              license
              mainProgram
              ;
            platforms = [ "x86_64-linux" ];
            sourceProvenance = [ lib.sourceTypes.binaryNativeCode ];
          };
        }
        // attrs
      );
  # These are resolved via dlopen, outside autoPatchelf's dependency scan.
  runtime = lib.makeLibraryPath [
    channel.icu
    channel.openssl
    channel.zlib
    channel.curl
    channel.krb5
    channel.sqlite
  ];
in
{
  radarr = release "radarr" {
    sourceRoot = "Radarr";
    installPhase = ''
      runHook preInstall
      mkdir -p "$out/lib/radarr" "$out/bin"
      cp -a . "$out/lib/radarr/"
      test -f "$out/lib/radarr/UI/index.html"
      ln -sf ${lib.getExe' channel.openur-ffmpeg "ffprobe"} "$out/lib/radarr/ffprobe"
      makeWrapper "$out/lib/radarr/Radarr" "$out/bin/Radarr" \
        --prefix LD_LIBRARY_PATH : ${runtime}
      cat > "$out/lib/package_info" <<EOF
      PackageAuthor=FateFlix
      PackageVersion=$version
      UpdateMethod=External
      UpdateMethodMessage=Update the locked FateFlix configuration to upgrade Radarr.
      EOF
      runHook postInstall
    '';
  };

  recyclarr = release "recyclarr" {
    sourceRoot = ".";
    installPhase = ''
      runHook preInstall
      # v9 starts its ephemeral server from the CLI's executable directory.
      install -Dm755 -t "$out/lib/recyclarr" recyclarr recyclarr-server
      makeWrapper "$out/lib/recyclarr/recyclarr" "$out/bin/recyclarr" \
        --prefix LD_LIBRARY_PATH : ${runtime} \
        --prefix PATH : ${
          lib.makeBinPath [
            channel.git
            channel.openssl
          ]
        }
      runHook postInstall
    '';
    doInstallCheck = true;
    installCheckPhase = ''
      runHook preInstallCheck
      export HOME="$TMPDIR" RECYCLARR_CONFIG_DIR="$TMPDIR/config"
      "$out/bin/recyclarr" --version | grep -F "$version"
      runHook postInstallCheck
    '';
  };

  kavita = release "kavita" {
    sourceRoot = "Kavita";
    installPhase = ''
      runHook preInstall
      app="$out/lib/kavita/backend"
      mkdir -p "$app" "$out/bin"
      cp -a . "$app/"
      test -f "$app/wwwroot/index.html"
      test -x "$app/kepubify"
      for dir in Assets I18N EmailTemplates; do
        test -d "$app/$dir"
      done
      makeWrapper "$app/Kavita" "$out/bin/kavita" \
        --prefix LD_LIBRARY_PATH : ${runtime} \
        --prefix PATH : "${channel.coreutils}/bin:$app" \
        --set KAVITA_ROOT "$app" \
        --run ${lib.escapeShellArg ''
          set -eu
          # NixOS provides the durable config (including appsettings, token
          # and databases) in WorkingDirectory. Kavita writes its base URL
          # into index.html at startup, so give it a private, writable copy.
          test -f "$PWD/config/appsettings.json"
          root=$(mktemp -d)
          ln -s "$PWD/config" "$root/config"
          ln -s "$KAVITA_ROOT"/{Assets,I18N,EmailTemplates,kepubify} "$root/"
          mkdir "$root/wwwroot"
          for file in "$KAVITA_ROOT"/wwwroot/*; do
            if [ "''${file##*/}" = index.html ]; then
              install -m600 "$file" "$root/wwwroot/index.html"
            else
              ln -s "$file" "$root/wwwroot/"
            fi
          done
          cd "$root"
        ''}
      runHook postInstall
    '';
  };
}
