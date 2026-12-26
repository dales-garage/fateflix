# Dependencies beyond Renovate

## Nix inputs

Tack owns every input in `.tack/pins.toml`, including Comin's transitive
flake-compat dependency. The reviewed lock starts with the deployed revisions.
Nix and Comin consume the equivalent `flake.lock`. CI compares both locks and
checks source identities, fixed policy revisions and shared dependencies.

In a clean checkout, run the updater with the repository's pinned Tack.

```console
python3 scripts/tack_inputs.py check
nix shell --inputs-from . nixpkgs#tack --command python3 scripts/tack_inputs.py update
git diff
```

Append pin names to update only selected inputs. The wrapper runs Tack
in isolation, copies revision data into the existing flake graph, refreshes
derived artifacts and verifies Nix can read the result without changing it.
If regeneration fails, keep the change out of production until both locks,
generated files and CI agree. Changing a source or channel also requires
updating the flake declarations and the corresponding Tack declaration.

The **Update Nix inputs with Tack** workflow runs Sunday at 11:15 UTC
for `--batch system` and 11:45 UTC for `--batch nixflix`. The two batches
cover all pins. Upstream NixFlix has a separate PR because its source patches
can require manual rebasing. The workflow also supports dispatch from main.
It skips a batch that already has an open PR. A read-only job
resolves inputs, then a separate publisher limits the patch to both locks,
the artifact fingerprint and generated Caddy and Navidrome files. It opens
a review PR and dispatches CI. Renovate's Nix manager and lock maintenance
are disabled.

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
| Native services, kernel patches, Python/Node libraries, build and documentation tools | Tack refreshes the three Nixpkgs locks. Host release channel, kernel series and interpreter compatibility remain reviewed choices |
| Plex Media Server | The supplemental updater verifies both Linux pins from the authenticated Plex Pass feed |
| Notifiarr, Maintainerr, Whisparr v2, Caddy replace-response | Renovate discovers versions/commits; the trusted artifact helper generates source and dependency hashes |
| Mylar3 and Stash | Renovate discovers container digests in `hosts/nixflix/containers.json` |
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

`update-packages.yml` runs supplemental discovery after a same-repository
Renovate package or container PR is merged into `main`. The merged-event job
checks out trusted `main`; it never executes the PR head. Closing an unmerged PR
does not trigger discovery. Existing pre-merge artifact generation stays separate.

Sunday's existing 12:30 UTC schedule and workflow dispatch run the same updater.
It yields while any Renovate or automated update PR is open. Deferred work is
retried by a later scheduled/manual run. Concurrent supplemental jobs serialize.
When changes exist, the publisher opens `automated/extra-dependencies` and
explicitly dispatches CI. It does not merge the PR or write to `main`; Comin
continues to deploy only reviewed merges.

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
