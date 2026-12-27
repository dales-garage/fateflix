# nixflix GitOps operations

Production is `dales-garage/fateflix` → protected `main` → Comin →
`nixosConfigurations.nixflix-production`. Comin polls every 60 seconds and uses
`switch`, making deployments persistent. Reboots are manual. Comin has no
testing branch configured. The staging output is for limited development
testing only, has Comin disabled, and is not a separate staging VM.

## GitHub setup and promotion

Install the [Mend Renovate GitHub App](https://github.com/apps/renovate) for this
repository only. App installation requires the repository owner's browser login;
repository configuration alone cannot install it. `renovate.json` explicitly
enables fork processing. Tack owns Nix inputs, so Renovate's Nix manager is disabled.

Protect `main` with the `CI required` check, strict/up-to-date status checks,
required PRs (zero additional approving reviews for this single-owner repo),
and disabled force pushes/deletion. Allow Actions to create PRs. Keep the
default token read-only and grant write permissions only to the update jobs.
Tack does not require repository-wide auto-merge.

FateFlix consumes upstream through the locked NixFlix source input. See
[the modular configuration guide](fateflix.md) for the adapter and update process.
Merge only after the required CI check passes. Keep production on protected
`main`. For a non-activating local build, run
`nix develop -c just build` in the checkout you want to validate.

### Choosing builds from the Nix dependency graph

CI selects candidate checks from changed paths, then evaluates their Nix
derivations. Isolated Python or Renovate job changes run their tool validation
and formatting. Changes to the shared Nix check runner select the full suite. A same-repository pull request update can reuse an earlier
successful build of the same derivation when its runner, workflow steps,
and execution flags also match. Nix includes transitive dependencies in
the derivation identity, so tool updates only invalidate the jobs that use
them. An unchanged pair of host closures also needs an unchanged secret
canary and host build recipe.

The gate links the earlier run and accounts for every candidate. A fresh full
flake evaluation runs alongside build planning. Python tests and selected
CI-tool validators are also fresh.
Network-dependent VM checks are always fresh when selected. Changes to the
PR's CI policy, forks, missing evidence, and explicit full runs use fresh
builds. Evidence expires after seven days and records only jobs that
actually ran successfully.

## Update ownership

| Group | Updates | Owner |
| --- | --- | --- |
| System dependencies | Nix inputs and derived Caddy and Navidrome artifacts | Tack and the artifact helper |
| Native releases | Homepage, Kavita, Radarr, Recyclarr and Tautulli | Tack fixed files and upstream release verification |
| Media applications | Mylar3, Stash and Shelfarr images, Maintainerr, Notifiarr and Whisparr v2 | Renovate plus artifact helper |
| Media add-ons | Kometa, Tracearr, Ryot, SeerrNG pilot and their data services | Skopeo in the Tack workflow |
| Supplemental dependencies | Plex Pass, Apprise digest and ABI-aware Jellyfin catalog | Post-Renovate-merge hook; scheduled/manual fallback |
| CI tooling | GitHub Actions and runtime versions recognized by that manager | Renovate |
| Major upgrades | Explicit major releases stay in separate PRs | Renovate; manual review |
| Upstream nixflix | `nixflix` input lock updates and synchronized artifact fingerprint | Tack and the artifact helper |
| TRaSH/Recyclarr policy and NixOS release channel | Deliberate policy/release changes | Owner; excluded from automatic upgrades |

The [Tack workflow](dependency-updates.md) runs daily at 11:15 UTC. Scheduled
and manual `all` runs prepare one PR for Nix locks, native releases, the
patched NixFlix input and add-on images. Only this combined PR can merge
automatically. Partial Tack batches, Renovate and supplemental PRs still
require manual merges.

Renovate allows one active branch/PR at a time, with a daily 06:00–10:59
America/Chicago window. Security alerts may bypass
Renovate's regular PR limit.

Renovate owns package discovery through `.github/package-versions.json`:
Notifiarr and Maintainerr use stable GitHub releases; Caddy's replace-response
plugin tracks an exact commit on its existing master branch. The Caddy server
itself and Navidrome plugin packages follow nixpkgs. Digest updates to `latest`
container tags have no reliable semantic-major classification and remain in the
media group for review. Jellyfin's plugin versions use upstream ABI metadata,
not application-wide semantic versioning; refreshing the catalog does not enable
plugins or change the independently pinned test/example selections.

The hosted Renovate app cannot run our Nix hash-generation scripts. When CI
is requested on a `renovate/**` branch, a read-only `workflow_run` job checks
the actor and matches the branch and commit to an open same-repository Renovate
PR targeting `main`. This works without enabling `pull_request_target`.
`update-packages.yml` runs reviewed **base-branch** scripts with read-only
permissions. The generator rechecks the PR head and reads package and container
data only. It updates hashes for Notifiarr, Whisparr, Maintainerr and Caddy
as needed. To retry an artifact failure on an unchanged PR, rerun
**Update artifacts** on GitHub. Tack owns the flake lock and regenerates
Navidrome options and Caddy's hash when nixpkgs changes.
The supplemental workflow refreshes the Jellyfin
catalog after merge so only one updater writes the catalog. Manual pushes do not trigger regeneration; use the local refresh command below.
The separate publisher only writes allowlisted
generated files, rejects a changed PR head, and never force-pushes. Its bot author
is ignored by Renovate's manual-edit detection so normal rebasing remains enabled.

A set of input fingerprints in `.github/update-artifacts.json` prevents CI from building
or accepting a version-only change before its hashes are generated. An initial
Renovate commit can briefly show this pending-artifact failure; the helper commits
the artifacts and explicitly dispatches CI on the completed branch. A failed
helper leaves the PR blocked. For `Update artifacts pending`, inspect the
generator log in the `Update artifacts` workflow first. Caddy resolves exact
commits through Go's module proxy, avoiding unauthenticated GitHub API quota.
Navidrome reads both `share/*.ndp` and `share/plugins/*.ndp` package layouts and
preserves the previous generated files if any plugin fails regeneration.
With the newer `withPlugins` API, the adapter defaults Navidrome's plugin engine
off for an empty selection, avoiding writes to a missing Nix-store directory.
The NixFlix adapter also supplies the matching Jellyfin helper alongside the
retained plugin modules, preserving their public source-spec options.
Input repository/channel changes require manual
artifact preparation rather than executing arbitrary PR-provided flakes. For a
manual update, edit the version manifest/lock first, then run
`python3 scripts/renovate-artifacts.py refresh --base origin/main`, review the
resulting diff, and commit it with the input change. This command runs local
scripts and does not publish or merge anything.

Jellyfin manifests cannot be discovered reliably through generic GitHub releases:
they combine multiple upstream catalogs and Jellyfin ABI constraints. The
supplemental updater refreshes that catalog, Apprise, and Plex Pass after a
Renovate update is merged, with the existing Sunday 12:30 UTC/manual fallback.
Plex Pass discovery uses the repository's `PLEX_PASS_TOKEN` Actions secret.
The updater uses a fresh branch for every run and waits only for an open
supplemental PR. It validates generated data again before publishing.
The five independent scheduled package updater jobs remain removed. The fallback
is outside Renovate's PR counter; a later bot run can still open its own PR.
See [dependency coverage and supplemental updates](dependency-updates.md) for the
inventory, intentional exclusions and `nix run .#update-extra-dependencies`.

The TRaSH and Recyclarr revisions stay fixed in the flake declarations
and Tack. The host tracks NixOS 26.05. Changes to those choices require
a separate policy review. The Tack workflow regenerates affected artifacts
before opening a PR. Resolve adapter patch failures before merging.

Each Tack PR runs full CI once through the normal pull request checks.
GitHub requires a maintainer to select **Approve workflows to run** on PRs
opened or refreshed with the built-in Actions token. Check the proposed
generated changes first. A separate manual CI dispatch cannot satisfy this
requirement.

For unattended CI, use a private [organization App with workload
federation](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/workload-federation-in-github-apps).
Install it only on `dales-garage/fateflix` with read/write access to Contents
and Pull requests. Leave protection bypasses disabled. Restrict its trust
policy to this repository, `.github/workflows/tack.yml`, `refs/heads/main`
and only `schedule` and `workflow_dispatch`. With no Tack PR open, set the
Actions repository variables `TACK_APP_CLIENT_ID` and `TACK_APP_SLUG`
(the slug excludes `[bot]`). No private key is needed. The publisher checks
the identity and uses the short-lived App token for both PR creation and
branch pushes. Leave both variables unset to keep the maintainer prompt.

When PR CI succeeds, **Merge tested Tack updates** runs only trusted code
from `main`. It verifies the PR number and commit against the successful
Tack publisher's artifact name without downloading the artifact. It also
requires both host builds, all CI jobs, checks and statuses to pass, a
clean protected PR and an unchanged base and head. It requests a normal
merge with the tested commit SHA. A draft, requested changes or manual
edits block merging. If the CI completion event is missed, the merge
workflow also checks for an eligible PR at minutes 07 and 37 of each hour.
Running it manually performs the same checks. Neither path starts CI,
approves a workflow or discovers updates. If CI fails the PR stays open.
The next daily run can refresh the same unedited bot PR after checking
its previous publication record. Records expire after seven days. If a record is missing or expired,
review and close the stale PR before running the combined updater again.

Token-driven merges may skip ordinary `push` workflows. Comin independently
polls `main` and deploys the merged commit. See
[GitHub's workflow-trigger behavior](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow).

CI planning uses Git and repository filenames only. It installs no Nix, fetches
no flake inputs, evaluates no derivations and creates no comparison worktrees.
The planner prints its duration and selected checks in the job log and summary.

| Changed files | Validation |
| --- | --- |
| Documentation | Formatting, docs build, Python tests |
| Production host or runtime scripts | Formatting, all host evaluation checks, both host builds, Python tests |
| Individual Nix test fixture | Formatting, that fixture, Python tests |
| Shared VM fixtures | Formatting, VM suite, Python tests |
| Shared modules, libraries, packages, flake inputs or unknown paths | Full Nix suite, both host builds, Python tests and Renovate validation |
| Generated Navidrome plugins | Formatting, Navidrome VM, Nix unit tests, docs build, host evaluation, both host builds and Python tests |
| CI infrastructure | Formatting, host evaluation checks, Nix unit tests, both host builds, Python tests and Renovate validation |

Grouped changes take the union of their scopes. Missing bases and manual full
runs select everything. Renames are treated as a removal and addition so moving
a host file into a documentation directory cannot hide its former scope.
Renovate validation runs only for relevant configuration/infrastructure changes
or full runs; ordinary Python tests no longer download Node and Renovate.

CI pins the Renovate validator and Node runtime in `.github/workflows/ci.yml`
and PyYAML in `.github/requirements-ci.txt`. Renovate maintains all three pins.
Raise the Node 24.x bound only after reviewing the pinned validator's supported
runtime and passing strict validation. PyYAML's pin comes from its
[official release](https://github.com/yaml/pyyaml/releases/tag/6.0.3).
A runtime-major proposal such as PR #58 should not be merged independently of
that compatibility review. Current `managerFilePatterns` and `baseBranchPatterns`
configuration stays intact; obsolete validators must not force a schema downgrade.

Documentation publication watches `integrations/**` and `capabilities/**` as
well as modules and libraries, because they contribute generated options. This
trigger does not enable GitHub Pages or change repository protection settings.

The catalog comes from VM test filenames and host `*-eval.nix` fixtures. Full flake evaluation is always required. The always-selected
formatting check also asserts that this catalog exactly matches exported flake
checks; a new or removed check cannot silently escape CI. Update
`tests/check-names.nix` and `scripts/ci-plan.py` together for new check categories.
Nix syntax, evaluation and assertion failures remain failures of the selected
Nix jobs. `CI required` accepts only planned skips and requires every selected
matrix, Python, Renovate and production job to succeed, including cancellation.

Planning is limited to three minutes. Non-VM Nix checks share one job and fetched
inputs; VM checks have separate runners. At most four matrix jobs run at once,
with one Nix build per runner, two build cores and one evaluation thread.
KVM is enabled only for VM checks. Network-requiring VM fixtures retain their
existing sandbox exception, detected from the fixture before scheduling rather
than by evaluating the derivation twice. Python, Renovate, Nix and production
jobs have explicit timeouts. CI builds validate both host closures; they do
not deploy, contact the media VM or run remux jobs.

Nix jobs run on GitHub-hosted Ubuntu runners using
`DeterminateSystems/determinate-nix-action`, pinned to a release and maintained
by the existing Renovate CI-tooling group. The action configures KVM for the
NixOS VM tests. CI needs Nix itself; it does not use Cachix or devenv and requires
no Cachix organization, cache, or token. SecretSpec remains part of production
credential provisioning and is not needed to initialize CI. Lightweight Python,
publishing and Pages deployment jobs do not install Nix.

## First deployment

Prerequisites: reviewed main with passing CI, SSH access as `marty`, sufficient
space on `/` and `/boot`, a fresh hypervisor snapshot, and consistent application
backups. Stop application writers while taking the final backup of databases,
settings, and queues; retain SecretSpec/pass recovery material separately. Old
September migration snapshots are not current backups.

On the VM, clone the reviewed repository and run:

```sh
git clone https://github.com/dales-garage/fateflix.git
cd fateflix
sudo bash scripts/gitops-bootstrap.sh /absolute/path/to/completed-backup
sudo comin status
sudo nixflix-health check
sudo cat /var/lib/nixflix-gitops/deployed.json
```

The bootstrap script records the prior system and copies `/etc/nixos` into
`/var/lib/nixflix-gitops`, builds the exact main SHA, switches persistently, then
removes the obsolete local flake/lock. `/etc/nixos/configuration.nix` explains
Comin ownership rather than retaining a stale independent deployment source.
The supplied backup directory records the operator's backup; the script does not
create a VM snapshot or establish that an arbitrary directory is a valid backup.
An operator who explicitly chooses to proceed without a fresh backup can pass
`--skip-backup`; that choice is recorded in `bootstrap-backup`.

SecretSpec/pass provisioning repairs incomplete generations and permission drift atomically; see [credential recovery](credential-recovery.md). Comin fetches the public
repository without credentials. No API keys or GitHub write tokens enter Git or
the Nix store. The pre-Comin deployment helper is retired; use the recovery
procedure below for an emergency rollback.

## Health and recovery

```sh
sudo comin status
sudo journalctl -u comin -u nixflix-health --since '-30 minutes'
sudo cat /var/lib/nixflix-gitops/health.json
curl --fail http://127.0.0.1:9199/health
```

Health uses live systemd, HTTP and authenticated API checks, locally cached NAS access/mount mode,
credential permissions, Seerr webhook configuration, and Notifiarr connections.
It never writes media or relies on historical ready-marker files. The report is
root-only. The loopback endpoint returns only healthy/unhealthy, rejects reports
older than 15 minutes or from another boot/generation, and exposes build/deploy
failures to Notifiarr's HTTP service checker. Notifiarr notification delivery
depends on the account's existing service-notification configuration and an
available Notifiarr client; journals remain available independently.

`deployed.json` records successful Comin activation, not proof of application
health. Automated checks allow up to two minutes for restarted services to become
ready before failing; manual checks return immediately unless `--wait` is given.
A build failure leaves the running generation intact. A post-activation
health failure does not automatically roll back. Cloud Plex webhooks and remote
notification delivery must be checked during rollout; the periodic probe uses
Plex's local API so cloud outages do not mark the VM unhealthy.

For recovery, suspend Comin and wait until `comin status` shows no deployment in
progress. Keep the daemon suspended while selecting a known-good generation:

```sh
sudo comin suspend
sudo comin status
sudo nix-env --profile /nix/var/nix/profiles/system-profiles/comin --list-generations
# Select a known-good generation from the list, then:
sudo nix-env --profile /nix/var/nix/profiles/system-profiles/comin --switch-generation GENERATION
sudo /nix/var/nix/profiles/system-profiles/comin/bin/switch-to-configuration switch
```

Comin generations live in `system-profiles/comin`; the original bootstrap and
pre-Comin generations are separately available in `/nix/var/nix/profiles/system`.
Keep Comin suspended until a reviewed revert/fix commit has merged into main.
Do not restart Comin or reboot before the fix: suspension is process-local.
Use a new revert commit, never a backward force push (Comin requires forward
history). Restart/resume with `sudo systemctl start comin` and `sudo comin resume`,
then check deployment and health. If activation changed database schemas, restore
the matching application backups before restarting the older application; a Nix
generation rollback alone does not reverse database migrations.

Keep three bootable Comin generations. During a separately scheduled reboot,
verify SSH, NAS, services and Comin return automatically. Finally merge a harmless
configuration change and confirm its SHA is deployed automatically. These live
acceptance checks require access to the VM and are not implied by passing CI.

Playback, capacity advisories, maintenance holds, retention reports, and the staged
acceptance procedure are documented in [operations](operations.md).

## Store maintenance and rollback roots

Both VM roles schedule the native Nix garbage collector weekly, Sunday at 04:15
in the configured host timezone, with up to 45 minutes of jitter. Missed runs are
caught up by the persistent timer. The service has low CPU/IO weight, nice level
19 and idle IO scheduling. This collects unreachable store paths; it does not
delete system profiles, booted/current systems or Comin's retained generations.
Comin continues to own its existing three boot entries, three successful
deployments and five total deployments. Old bootstrap/system profiles remain
roots until an operator deliberately reviews them.

Native `nix.gc.automatic`, `dates`, `randomizedDelaySec` and `persistent` options
can override these defaults. `nix.gc.options` must remain empty: this appliance
rejects extra CLI options rather than risk generation-deletion flags. Do not use
`nix-collect-garbage -d` as routine cleanup. Separately, Nix's build-time GC starts
below `nix.settings.min-free` and targets `max-free`; defaults follow the existing
root critical/warning thresholds (10/20 GiB). Setting `min-free = 0` disables
build-time GC; `max-free` must still be greater. Neither collector can reclaim
live roots or application state, and these thresholds are not a disk reservation.

After an authorized rollout, inspect `systemctl list-timers nix-gc.timer`,
`journalctl -u nix-gc`, root free space and the Comin/current/booted profile roots.
Check that a retained known-good generation still exists before any cleanup
outside this policy. Repository evaluation checks policy and command construction;
it does not run garbage collection on the VM or establish current disk pressure.
