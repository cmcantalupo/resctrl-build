# Diamond Rapids PMT fallback

This page describes the Diamond Rapids (DMR) part of the PCI DVSEC provider
that [Design](design.md#aet-discovery) introduces. No DMR runtime result
exists yet.

The PCI fallback recognizes DMR telemetry on kernels without the native PMT
feature-group API. It supplies GUID-to-feature mappings and fixed platform
RMID assumptions, not another implementation of AET counters. No host PMT,
VSEC or TPMI driver is replaced.

| Feature | GUID | Assumed usable RMIDs |
|---|---|---|
| Energy | `0x47903099` | 256 |
| Performance | `0x1415910a` | 256 |

The GUIDs correspond to the public Intel-PMT
[energy](https://github.com/intel/Intel-PMT/blob/7c226e5594cf43f03137a69aab79a6a295922afb/xml/DMR/OOBMSM/RMID-ENERGY/dmr_aggregator.xml)
and [performance](https://github.com/intel/Intel-PMT/blob/7c226e5594cf43f03137a69aab79a6a295922afb/xml/DMR/OOBMSM/RMID-PERF/dmr_aggregator.xml)
definitions. The usable RMID assumptions come from platform feature-discovery
metadata, **not** the XML row count. This fallback does not read that metadata
at runtime. Firmware/SKU variants with different capacity require the native
PMT API; these fixed values must be qualified against deployed hardware.
CWF's existing energy/performance counts of 576/256 are unchanged.

## When counters become available

The selected Linux source must also contain DMR AET descriptors and event
registrations. The default `LINUX_REV` (`v7.3`) gets them from the temporary
[DMR backport](../patches/pending/0001-x86-fs-resctrl-Add-event-group-descriptions-for-Inte.patch).
Synchronization skips the patch only after verifying the entire change is
already present.

The backport is Tony Luck's upstream commit
[`50e5282df427`](https://github.com/torvalds/linux/commit/50e5282df427830fcd810e553f0e355d9cccb3e2)
(first in v7.4-rc1), with its paths adapted to the copied source,
not independent resctrl event definitions. The backport retains its authorship
and review tags, which do not cover our integration/fallback. Remove it after
the default Linux baseline incorporates the change. See the
[temporary patches](building.md#temporary-patches).

Upstream remains responsible for layout validation, event enablement and
counter reads. Where the host exports the PMT feature API, it is used instead
of this fallback and supplies firmware capacity and package information.

No host driver is replaced or asked to register with this copy. This does not
provide new device-unbind notifications. Copied AET callbacks are not exported,
avoiding collisions with the host's built-in resctrl.

## Validation and remaining limits

Run `python3 tests/check-pmt-fallback.py` from the repository root. It compiles
the real fallback table and lookup function into a userspace harness and checks
CWF/DMR feature mappings, fixed counts and rejection of mismatched features
and unknown GUIDs. It needs a C compiler, not hardware or Intel-PMT XML, and
does not test upstream event definitions or counter algorithms.

The source-sync tests in `make test` (`tests/unit/test_source_sync.py`)
check both source-selection paths, independent target kernfs, pending-patch
apply/skip/conflict handling, and compatibility transformations. A successful build alone is not evidence that a provider
was connected: inspect provider references and copied callback exports too.

These checks do not establish firmware behavior or hardware support. The
fallback's NUMA-based package attribution (a PCI-bus guess without a node),
incomplete discovery reporting and PCI-device
lifetime limitations remain. No DMR runtime result is claimed.

The active-reader/device-removal gap is open. Unmount and unload
the module before intentionally unbinding or removing its telemetry devices;
surprise removal while AET is active is not qualified.
