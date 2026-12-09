---
name: Upstream source bump
about: Update the pinned Linux resctrl source
title: 'build: update the pinned resctrl source to [...]'
labels: ''
assignees: ''
---

See the [contribution guide](https://github.com/intel/resctrl-build/blob/main/CONTRIBUTING.md).
This changes the copied resctrl source, not the target kernel or its kernfs.

Open this within about two weeks of the mainline release. The change is
released as the next minor version once hardware qualification passes (see
[Releasing](https://github.com/intel/resctrl-build/blob/main/docs/releasing.md#following-upstream)).

## Source change

- Source repository and reason:
- Old and new pinned commit IDs:
- Relevant upstream resctrl commits between them:

<!-- Include fs/resctrl, arch/x86/resctrl, the older
arch/x86/kernel/cpu/resctrl location, include/linux/resctrl*.h and
arch/x86/include/asm/resctrl.h when reviewing history. Consult scripts/manifest.txt
for the actual copied inputs, including PMT headers. Do not assume a fixed layout. -->

## Integration impact

- Manifest or mechanical rename rules affected:
- Permanent patches that change or become unnecessary:
- Pending patches applied, already in the baseline, or ready for removal;
  include the generated PENDING_PATCHES report and provenance of new backports:
- New required kernel symbols (census-build/census-undef results), with any
  added stubs or compatibility probes:
- Changes to host API assumptions or consumer ABI:
- New AET platforms or GUIDs in the copied `intel_aet.c`: the PCI DVSEC
  fallback has no source for them, so each needs a manual entry (GUID,
  feature, fixed RMID count) in the table in `compat/pmt_dvsec.c`, with a case
  in `tests/check-pmt-fallback.py`. Without one, the fallback logs "no AET
  telemetry region recognized" on that platform:

## Revision references and target kernfs

- Update the applicable defaults in the Makefile: `LINUX_REV` (a release tag)
  and `LINUX_COMMIT` (the commit the tag peels to, checked by `make sync`);
  tests/os-matrix/build.sh reads both. Update
  README build examples.
- Record each target's independent kernfs revision or distribution source.
- Do not relabel historical runtime results as validation of the new source.

## CHANGELOG

- Entry added under `[Unreleased]`:

## Validation

- Source synchronization: zero-fuzz patch results and UPSTREAM_TAG:
- Integration tests, including `make test-source-sync`:
- Rebuilt kernels/OS-matrix rows, native/forced paths, warnings and build logs:
- Hardware tests actually run: host/CPU, kernel, `rdt=` and runner results:
- Tests not run, unresolved conflicts and remaining qualification:
