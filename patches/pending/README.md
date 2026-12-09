# Pending Linux changes

This queue carries temporary upstream feature backports, separate from the
permanent module-integration patches in the parent directory. Host kernel
drivers are not replaced. Patches retain their source commit, author and
review provenance; those reviews do not cover resctrl-build's integration.

Source synchronization applies the module-integration queue first, then this queue in filename order,
with zero fuzz. A pending patch is skipped only if a full
reverse dry-run succeeds, demonstrating that all its hunks are already in
the copied source. A partially present or conflicting patch fails the sync;
it is not silently skipped.

Applied/already-present status and patch SHA-256 are recorded in
`upstream/PENDING_PATCHES`; the selected source commit and baseline are in
`upstream/UPSTREAM_TAG`. Remove each patch when the default Linux source
baseline incorporates the change. If later upstream edits make an equivalent
change no longer match the reverse check, review and remove/update the patch
rather than bypassing the failure.

| Patch | Source | Removal condition |
|---|---|---|
| `0001-x86-fs-resctrl-Add-event-group-descriptions-for-Inte.patch` | Tony Luck's upstream patch `50e5282df427830fcd810e553f0e355d9cccb3e2` | Default Linux source contains DMR descriptors and both event registrations |

See [Temporary patches](../../docs/building.md#temporary-patches)
and [DMR AET fallback](../../docs/dmr-aet.md) for what the DMR patch enables.
