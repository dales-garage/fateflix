{ channel, pins }:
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
  # .NET loads these libraries at runtime. Each wrapper also supplies the time
  # zone database so scheduled tasks can resolve the host's local time.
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
        --set-default TZDIR "${channel.tzdata}/share/zoneinfo" \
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
        --set-default TZDIR "${channel.tzdata}/share/zoneinfo" \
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
    # The server can exit successfully even when scheduler startup fails.
    # Require the API and the bundled web client in an empty, private state dir.
    doInstallCheck = true;
    installCheckPhase = ''
      runHook preInstallCheck
      (
        export HOME="$TMPDIR" TZ=America/Chicago DOTNET_PROCESSOR_COUNT=2
        unset TZDIR
        cd "$(mktemp -d)"
        mkdir config
        printf '{"IpAddresses":"127.0.0.1","Port":5000,"TokenKey":"%s"}\n' \
          "$(head -c 48 /dev/urandom | base64)" > config/appsettings.json
        "$out/bin/kavita" > service.log 2>&1 &
        pid=$!
        trap 'kill "$pid" 2>/dev/null || true; wait "$pid" || true' EXIT
        for attempt in {1..90}; do
          if ${lib.getExe channel.curl} -fs --max-time 3 http://127.0.0.1:5000/api/health >/dev/null; then
            ${lib.getExe channel.curl} -fsS --max-time 5 http://127.0.0.1:5000/ > index.html
            test -s index.html
            exit 0
          fi
          kill -0 "$pid" 2>/dev/null || break
          sleep 1
        done
        tail -n 25 service.log
        exit 1
      )
      runHook postInstallCheck
    '';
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
        --set-default TZDIR "${channel.tzdata}/share/zoneinfo" \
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
