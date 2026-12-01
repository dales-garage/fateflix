{
  lib,
  stdenvNoCC,
  fetchFromGitHub,
}:

stdenvNoCC.mkDerivation {
  pname = "stash-path-parser";
  version = "1.0-862f16b";

  src = fetchFromGitHub {
    owner = "stashapp";
    repo = "CommunityScripts";
    rev = "862f16b20ad33ef2bfcfd5e1182f164e9cf25540";
    hash = "sha256-SUsYarYIMgK0z8earZGxfGF1SNUfoMNW4RwG+5ab2vs=";
  };

  patches = [ ./strict-scene-hook.patch ];
  dontBuild = true;

  installPhase = ''
    runHook preInstall
    mkdir -p "$out"
    # Stash loads the YAML directly. A package-manager manifest would allow it
    # to schedule an automatic update for this flake-managed plugin.
    install -m 0444 plugins/pathParser/{pathParser.js,pathParser.yml} LICENSE "$out/"
    runHook postInstall
  '';

  meta = {
    description = "Patched Path Parser plugin for Stash";
    homepage = "https://github.com/stashapp/CommunityScripts/tree/main/plugins/pathParser";
    license = lib.licenses.agpl3Only;
  };
}
