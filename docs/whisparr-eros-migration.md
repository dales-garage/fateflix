# Whisparr v2 to Eros

Eros uses a scene database and needs its own app data directory. Start it on a
loopback preview port with no enabled download clients or indexers. Use the
same stable Eros build for preview and production. Keep the v2 service running
while checking the library and wanted list.

## Stage and verify

- Make a SQLite online backup of the v2 database and run `PRAGMA quick_check`.
  Retain the v2 application data, including its configuration and history, for
  rollback.
- Match existing files by Stash’s actual host path, file size and StashDB scene
  ID. Record unrecognized files and duplicate scene IDs in a root-only ledger.
- Stage exact matches as hardlinks in a separate NAS directory. Add each scene
  with its matched profile, monitoring disabled and search on add disabled.
  Compare the Eros file path and inode to the original after the scan.
- Resolve monitored v2 episodes without a file by matching the studio, date and
  title. Stage exact matches with their original profiles and downloads disabled.
  Keep unresolved and ambiguous items in the private migration ledger.
- Check the Prowlarr and SABnzbd connections against the preview with normal
  connection tests. Preserve the production Prowlarr application until cutover.
- Verify the MP4 preferences through Eros’s parse API with `AV1.mp4`,
  `x265.mp4`, and `x264.mp4` samples. A generic MP4 should score 500 and an
  MKV should score 0.

## Cut over

Reconcile any v2 changes made during staging and account for its active download
queue. Resolve unmatched items or agree on their disposition before migrating
monitoring. Place the final Eros root in the library shared with Stash and the
conversion worker. Test Stash's `moveFiles` mutation on a representative file
and verify it retains the same scene and file IDs, rating, and play history.
Keep a log of old and new paths and verify the Eros import hook before handing
off the remaining paths.

Once the final Eros library and its backup are ready, stop the preview and
pause the v2 import worker at a safe point. Retain its job directory and reconcile
any unfinished file changes. Keep the v2 application directory at
`/var/lib/whisparr` and the verified Eros app data at `/var/lib/whisparr-eros`.
Set the Eros production bind and port and record the validation in
`/var/lib/whisparr-eros/.eros-migration-verified`. Enable the Eros capability
through the normal Comin rollout. The conversion worker keeps separate state
for Eros because the two databases assign unrelated IDs to the same files.

Verify live service health, the library inventory, Stash metadata, codec
scores, and connection and import tests. Transfer Prowlarr and enable the
download client and monitoring only after the existing queue is accounted
for. Keep the archived v2 state until the new setup has run successfully.

For rollback, stop Eros and restore the v2 Comin generation and Prowlarr
application configuration. Use the path ledger to undo any file moves before
starting v2 with its original application directory and conversion state.
