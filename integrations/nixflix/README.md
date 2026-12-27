# How FateFlix consumes NixFlix

FateFlix is a downstream appliance flake. Its `nixflix` input points to
`github:kiriwalawren/nixflix/main` as a full flake input with shared dependencies
following FateFlix inputs. The adapter consumes its locked `outPath` so the
existing patches remain applied; upstream outputs are also available. NixFlix supplies the media
configuration modules; FateFlix adapts them and builds its own host composition
on top.

The daily [Tack workflow](../../docs/dependency-updates.md) includes upstream
NixFlix in one combined PR. Automatic merging requires full CI, including
patch validation, evaluation and both host builds. Select `nixflix` to update
only the upstream source and merge that PR manually after CI passes.

`default.nix` assembles the source-only IFD from the upstream revision pinned in
`flake.lock`, in this order:

1. Apply `patches/` to the fetched upstream source.
1. Overlay verbatim `vendor/modules/` files, documented by their provenance.
1. Overlay maintained `compatibility/` modules at their upstream module paths.
1. Overlay `plugins/jellyfin/` and `plugins/navidrome/` into their module trees.
1. Overlay the repository's `pkgs/` definitions.

The assembled paths preserve relative imports expected by upstream modules.
The repository directories are not independently imported as NixOS modules.
`modules/integrations/nixflix.nix` owns the `nixflix-api` Den aspect.
The aspect, test fixtures and Navidrome updater share the internal
`module.nix` adapter. It supplies upstream declarations without activating
the media service stack.

`plugins/` owns maintained manifests, generated definitions and updater scripts.
The plugin update allowlists, Renovate configuration and CI planner use these
source locations. Changing the assembly, vendor sources or compatibility code
selects the full integration suite.

The complete appliance is exported as `nixosConfigurations.fateflix`.
FateFlix does not export standalone NixOS modules. See the
[architecture guide](../../docs/fateflix.md) for how capabilities and hosts
consume this integration.

The Navidrome user-permission compatibility patch runs after copying the retained
vendor snapshot. Plugins default to no user access; select `users` (Navidrome user
IDs) or explicitly set `allUsers = true` for plugins requiring that capability.
The snapshot and its recorded hashes remain unchanged.
