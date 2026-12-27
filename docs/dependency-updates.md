# Dependency updates

## Nix inputs

Tack owns every input in `.tack/pins.toml`, including Comin's transitive
flake-compat dependency. The reviewed lock starts with the deployed revisions.
Nix and Comin consume the equivalent `flake.lock`. CI compares both locks and
checks source identities, fixed policy revisions and shared dependencies.

In a clean checkout, run the updater with the repository's pinned Tack.

```console
python3 scripts/tack_inputs.py check
nix shell --inputs-from . nixpkgs#tack nixpkgs#skopeo --command python3 scripts/tack_inputs.py update --batch all
git diff
```

Replace `--batch all` with pin names to update selected Nix inputs. The wrapper runs Tack
in isolation, copies revision data into the existing flake graph, refreshes
derived artifacts and verifies Nix can read the result without changing it.
If regeneration fails, keep the change out of production until both locks,
generated files and CI agree. Changing a source or channel also requires
updating the flake declarations and the corresponding Tack declaration.

The **Update Nix inputs and media images with Tack** workflow runs daily at
11:15 UTC. Scheduled runs and manual `all` runs from `main` combine NixFlix,
other moving Nix inputs, media images, native releases and generated files
in one PR. Discovery is read-only. A separate publisher checks the base and
allowed files before opening or refreshing the PR. With GitHub's built-in
token, a maintainer must select **Approve workflows to run** on that commit
to start CI. See [the merge policy](gitops.md).

Only the combined PR created by the bot can merge automatically. The exact
PR run must pass all checks and both host builds against the latest
`main`. Failed CI leaves the PR open. The next daily run can fast-forward
the same branch and retry full CI only if nobody has edited the bot's PR.
Draft status, requested changes or manual edits block automatic merging.

To isolate a failing upstream patch or registry, resolve any open Tack PR
first. Run the workflow from `main` with `system`, `nixflix`, `images` or
`native`. These partial batches require a manual merge.

### Native package selection

Homepage, Kavita, Radarr (HD and 4K), Recyclarr and Tautulli use upstream
stable releases. Their separate Tack project in `pkgs/direct-media/.tack`
locks downloads as files, so they need no entries in the NixOS flake graph.
The daily `all` batch and manual `native` batch both run this resolver.

```console
nix shell --inputs-from . nixpkgs#tack --command python3 scripts/direct_media.py update
python3 scripts/direct_media.py verify --base HEAD
git diff -- pkgs/direct-media
```

The resolver checks all five versions against GitHub's latest stable releases.
A missing asset, unexpected tag or changed hash for an existing version stops
publication. CI verifies changed tags and the published Linux x64 asset digests
for Radarr, Kavita and Recyclarr. Nix checks every download against its fixed
hash, builds Homepage and Tautulli from release archives and checks Homepage's
pnpm dependency hash. The updater refreshes that hash when Homepage changes.
CI checks the selected versions for both hosts and runs the Radarr and
Recyclarr integration tests with the same packages. Recyclarr 9 starts its
server on demand and reads the final private config from `recyclarr.yml`.
Its TRaSH and template policy inputs stay pinned separately.

SABnzbd runs the media package selected by
`nixflix.usenetClients.sabnzbd.package`. Komga follows the unstable channel
and Sonarr follows the host channel.
The daily run summary compares 15 selected versions against stable GitHub
releases. A gap can mean Nixpkgs still needs to package a release. Review
missing feed data separately. Whisparr Eros follows its Nixpkgs package
and Plex Pass uses the authenticated feed below.

### Image updates

The same workflow runs `scripts/media_images.py` with Skopeo for registry
metadata. The manifest records a release tag and digest. Quadlet receives
the digest reference. CI checks the allowed repository and release track,
compares changed pins to their Linux amd64 releases and rejects downgrades.
The SeerrNG pilot gets an image drop-in on production. Its original
local Quadlet supplies the port, state volume and startup policy. Hosts
without that unit never start a pilot. After systemd reloads the Quadlet,
`nixflix-seerrng-image` compares its running image with the pin. Only an
active pilot on a different image gets a restart.

The NAS recovery timer checks the NixOS switch lock before starting
services. During activation the timer defers to its next tick so it cannot
restart a stopped service using the previous generation's definition.

The database tracks allow PostgreSQL 18 on Alpine 3.24 for Ryot, Redis
8.12 on Alpine 3.23 for Tracearr, and PostgreSQL 18 with TimescaleDB
2.29.1. Changes to those tracks require an explicit compatibility review
and a backup before any migration.

## Supplemental updates

Run these from a Git checkout on the NixFlix VM.

```console
nix run .#update-extra-dependencies -- audit
nix run .#update-extra-dependencies -- refresh --dry-run
nix run .#update-extra-dependencies -- refresh
git diff
```

The default is the offline audit. Refresh requires a clean checkout and prepares
reviewable changes; it does not commit, push, merge or activate a system. It can
run on a completed Renovate branch or on `main`. Commit pending local work first.
The app supplies Git, Skopeo and the existing Jellyfin updater's tools.

## Inventory and ownership

The audit checks tracked Nix image/source/hash pins, every locked flake input,
the package release manifest and the container manifest. It verifies custom
manager discovery against the actual regular expressions in `renovate.json`.
Native packages and their transitive dependencies are covered by their locked
Nixpkgs package sets, rather than independent versions in capability modules.
The machine-readable ownership rules are `scripts/dependency-coverage.json`.
CI rejects newly discovered literal pins or manifest entries without ownership.

| Dependency | Update mechanism |
| --- | --- |
| Homepage, Kavita, Radarr, Recyclarr and Tautulli | Dedicated Tack fixed files, release checks and package builds |
| Other native services, kernel patches, Python/Node libraries, build and documentation tools | Tack refreshes the three Nixpkgs locks. Host release channel, kernel series and interpreter compatibility remain reviewed choices |
| Plex Media Server | The supplemental updater verifies both Linux pins from the authenticated Plex Pass feed |
| Notifiarr, Maintainerr, Whisparr v2, Caddy replace-response | Renovate discovers versions/commits; the trusted artifact helper generates source and dependency hashes |
| Kometa, Tracearr, Ryot, SeerrNG pilot and their three data services | Stable registry tags and digests via Skopeo in the Tack workflow |
| Mylar3, Shelfarr and Stash | Renovate discovers container digests in `hosts/nixflix/containers.json` |
| Apprise | Supplemental refresh resolves `docker.io/caronc/apprise:latest`, requires Linux amd64 and pins the registry's top-level digest |
| Jellyfin plugin catalog | Supplemental refresh uses the existing ABI-aware source aggregator and verified download hashes |
| Navidrome generated plugin options | Existing artifact helper regenerates from the selected Nixpkgs plugin bundles when that lock changes |
| Other flake inputs, including upstream NixFlix and documentation theme | Tack and the artifact helper |
| TRaSH Guides and Recyclarr templates | Deliberate policy pins; automatic refresh excluded |
| Seerr 3.5.1 fallback | Minimum compatibility override; newer `nixpkgs-media` Seerr supersedes it automatically, removal/change requires review |
| Vendored plugin implementations and source list | Deliberate source snapshot with checked provenance; never overwritten by catalog refresh |
| Jellyfin examples and test plugin selections | Independent regression fixtures; never rewritten by supplemental discovery |
| Historical Readarr, Whisparr, Notifiarr, Bazarr, Audiobookshelf and Tautulli image entries | Retained migration records; these services run natively, so unused container pins are not refreshed |
| GitHub Actions and supported runtime declarations | Renovate's GitHub Actions manager |
| CI's PyYAML installation and Renovate validator | Exact pins in `.github/requirements-ci.txt` and `ci.yml`; Renovate requirements/custom managers keep them in the CI tooling group |

This is an audit of repository-owned pins, not a vulnerability scanner or an
inventory of live credentials, databases, media or remote service endpoints.
Review intentional ownership rules when adding a dependency in an existing
manual compatibility module; path ownership is not proof of runtime compatibility.

## Plex Pass releases

FateFlix uses the Nixpkgs Plex wrapper with a checksum-pinned Plex Pass package.
Set the `PLEX_PASS_TOKEN` repository Actions secret to a Plex owner token to
include Plex in the existing weekly supplemental update PR. Discovery sends
the token only to `plex.tv`. The PR publisher receives the verified version,
download URLs and hashes.

To refresh locally, enter the Plex owner's token when prompted or pass
`--preferences PATH` for a readable local Plex preferences file.

```console
python3 scripts/update-plex-pass.py --dry-run
python3 scripts/update-plex-pass.py
git diff -- pkgs/plex-pass/sources.json
```

The refresh checks the account subscription and verifies both Linux downloads
against the feed before updating the pin. Review the resulting change through
the normal PR and Comin deployment workflow. Nix builds use the pinned public
download URLs and SHA-256 hashes.

## Automatic hook

`update-packages.yml` watches pushes to `main` that change package versions or
container pins. A read-only job checks GitHub for a merged, same-repository
Renovate PR with that exact merge commit. Only then does supplemental discovery
run on trusted `main`. Closing an unmerged PR does not trigger discovery.
The separate pre-merge job listens for CI requests on Renovate branches and
checks the bot identity, open PR and current head before generating artifacts.

Sunday's existing 12:30 UTC schedule and workflow dispatch run the same updater.
Only an open same-repository supplemental PR targeting main defers discovery.
Closed branches can be retained. The publisher rechecks main and validates
the allowed data before opening a fresh `automated/extra-dependencies-<run>-<attempt>`
branch and dispatching full CI. Supplemental PRs require a manual merge.

Discovery runs in a temporary detached Git worktree. Registry, platform,
manifest, hash or artifact-validation failures prevent any files being copied
back. A dirty or concurrently changed checkout is rejected. The allowed outputs
are Apprise's image reference, the Jellyfin catalog and, with authenticated
discovery configured, the Plex Pass pin. Other edits to the module that defines
Apprise's image are rejected. Applying the prepared files
uses individual atomic replacements with rollback on ordinary write failures;
it is not a crash-atomic multi-file transaction.

The catalog retains previously verified entries and versions when sources
temporarily disappear. A previously published version changing bytes, or a
plugin changing identity, requires manual review. Intentional removals remain a
manual catalog edit. A successful refresh means the available catalogs were
processed, not that every remote repository was reachable.

## Organization transfer

The canonical repository is `dales-garage/fateflix`. On `marty@10.69.0.18`,
the administrator checkout is `/home/marty/fateflix`; its origin uses
`https://github.com/dales-garage/fateflix.git`. Upstream remains
`kiriwalawren/nixflix`. Internal NixFlix module names, service names and state
paths retain their existing names. Router configuration ownership comments
retain the original repository name so previously managed files remain recognized.

GitHub App installations belong to the account that installed them. Install
[Renovate](https://github.com/apps/renovate/installations/new) in `dales-garage`
and explicitly select `fateflix`, which remains a fork. The existing
`forkProcessing: enabled` configuration and dependency dashboard are retained.
Check other app installations under the organization's Settings → GitHub Apps.
GitHub Actions itself needs no separate app installation.

CI accepts merge queue `merge_group` events and compares the candidate against
`merge_group.base_sha`, including earlier queued changes. Before enabling a
merge queue for `main`, require `CI required` and choose the desired merge
method. A public organization repository supports merge queues on GitHub Free.
This migration does not enable a queue or change branch protection.
