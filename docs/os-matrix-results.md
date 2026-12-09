# Distribution kernel matrix: results, October 2026

> **Record.** The results of the runs on 2026-10-06 to 2026-10-08, kept for
> their findings and not updated since. The
> [December 2026 results](#december-2026-results-v73-562efd2) at the end are
> the runs on upstream v7.3. [Status](status.md) has the current
> state, and [Testing](testing.md#distribution-kernel-matrix) explains how to
> run the matrix.

`tests/os-matrix/` builds the module against each distribution's own kernel
packages and tests it on a Clearwater Forest system (Ubuntu 26.04, 1 socket,
144 CPUs, with a 7.0.12 kernel as the known-good default). Each test
kernel is booted once with `grub-reboot` (SLES 15 with `kexec`, finding 4);
smoke.sh and conformance.sh run with the default `rdt=` and with `rdt=perf`.

Upstream resctrl `v7.2-rc6-59-g0d8395707651`; resctrl-build `93ea8f3` plus the
fixes listed below.

## Results

| Distribution | Kernel | AET via | Boot | Smoke default / perf | Conformance default / perf |
|---|---|---|---|---|---|
| Ubuntu 26.04 | 7.0.0-38-generic | PMT API | ok | pass / pass | pass+ / pass+ |
| RHEL 10 (Rocky) | 6.12.0-211.62.1.el10_2 | PMT API | ok | pass / pass | pass+ / pass+ |
| Fedora 43 | 7.2.9-100.fc43 | PMT API | ok (after fix 1) | pass / pass | pass+ / pass+ |
| RHEL 9 (Rocky) | 5.14.0-687.54.1.el9_8 | PMT API | ok | pass / pass | pass+ / pass+ |
| Debian 13 | 6.12.111+deb13-amd64 | PCI DVSEC | ok | pass / pass | selftest flake (note a) / pass+ |
| SLES 16 (Leap 16.0) | 6.12.0-160000.38-default | PCI DVSEC | ok | pass / pass | pass+ / pass+ |
| Ubuntu 24.04 GA | 6.8.0-146-generic | PCI DVSEC | ok | pass / pass | pass+ / pass+ (finding 3) |
| Azure Linux 3.0 | 6.6.157.1-1.azl3 | PCI DVSEC | ok | pass / pass (after fix 2) | module alone: pass / pass (note b) |
| SLES 15 (Leap 15.6) | 6.4.0-150600.23.103-default | PCI DVSEC | not from GRUB; ok with kexec (finding 4) | pass / pass | pass+ / pass+ |
| Amazon Linux 2023 | 6.1.180-225.360.amzn2023 | PCI DVSEC | not booted: no igb driver | — | — |

pass+ means the trees, the selftests and the behavioural suite match the
kernel's own resctrl, and the module adds entries: AET (`info/PERF_PKG_MON`,
`mon_data/mon_PERF_PKG_00/*`) and on 6.12 and older `info/L3_MON/mbm_assign_mode`.
None of these stock kernels exposes AET through its own resctrl, either for
lack of the code (before v7.0) or because PMT telemetry is a module.
These results were recorded while `target.sh` still upgraded such a failed
conformance run to pass+, which has since been removed. `conformance.sh` now allows
exactly these extra entries, and MBM/MBA failures that both filesystems
share (note a), itself and reports PASS; replayed, the SLES 15 artifacts
pass in both modes.

Note a: on Debian 13 the kernel selftests MBM and MBA passed under the
kernel's resctrl and failed under the module with "Unable to find iMC
counters". On the other rows both filesystems fail them the same way; this
is the known upstream selftest bug (`num_of_imcs()` reads past
`uncore_imc`), whose result depends on the environment, not the module.

New selftest builds carry [the iMC name fix](../tests/selftests-imc.patch):
bare `uncore_imc` names reach the existing event parser without reading past
NUL. The matrix rebuilds cached selftests when the build script or carried
patches change. This fixes discovery, not the MBM/MBA measurements themselves.
The historical results above have not been rerun with this patch. New runs no
longer automatically waive MBM/MBA failures. Historical replay or an explicitly
reviewed exception requires exact kernel and binary hashes, an issue/reason,
and an expiry; see [the evidence policy](../tests/README.md). This does not
relabel the historical results or claim the fixed selftests passed on hardware. Upstream
submission and Clearwater Forest stability validation are still outstanding.

The PCI DVSEC rows are the first runs of the module's own AET discovery on
kernels without the PMT feature-group API: on 6.4, 6.6, 6.8 and 6.12 it found the
telemetry regions and read counters.

Note b: Azure Linux's kernel has no resctrl of its own, so conformance.sh
checks the module alone: selftests as on every row (MBM/MBA fail as in note
a), behavioural suite 28 PASS, no FAIL. It is also the first hardware run
of the XArray task storage ("task ids in xarray"), which the module uses
when `task_struct` has no closid/rmid fields.

## Findings

1. **Fedora's kernel loads modules with `/usr/bin/modprobe`**
   (`CONFIG_MODPROBE_PATH`); Ubuntu has it in `/usr/sbin`. No module loaded
   on demand, `/boot/efi` (vfat, a module) failed and the host stopped in
   emergency mode. Fixed in the test packaging (a symlink at the kernel's
   path) and caught by `target.sh preflight` from now on.
2. **Kernels without `CONFIG_X86_CPU_RESCTRL`** (Azure Linux 3.0, Amazon
   Linux 2023) never read CPUID leaf 0xF into `boot_cpu_data`, so
   `x86_cache_max_rmid` is -1, `num_rmid` 0 and `rdt_get_l3_mon_config()`
   divides by zero at insmod (`divide error`, captured by kdump). Fixed:
   the module runs upstream's `resctrl_cpu_detect()` itself on such kernels. conformance.sh now tests
   the module alone when the kernel has no resctrl to compare with.
   Verified on Azure Linux 3.0 (smoke and conformance pass in both modes).
3. **6.8 (Ubuntu 24.04 GA): resctrl could not be unmounted after the CMT
   selftest** (`umount: target is busy`, rmmod "in use"), failing the
   rest of the row. Resolved, not a module bug: during the run an
   interactive ssh session (a demo, from another workstation) had its
   working directory in `/sys/fs/resctrl/mon_groups` and created a monitor
   group there (journal: login 00:21:23 UTC, `mkdir hello` 00:21:40 UTC
   on 2026-10-07, real time; the host's clock ran 2 h ahead). A shell inside
   the mount keeps it busy. A later run on the same kernel, alone on the
   host, passed smoke and conformance in both modes. conformance.sh now
   records the holders of a busy mount
   (`fuser`, `lsof`) and retries the unmount after 5 s.
4. **SLES 15 SP6 kernel 6.4 does not start from the test host's GRUB**
   (Ubuntu 26.04, shim 15.8, GRUB 2.14). Set with `grub-reboot`, the host
   ends at the GRUB menu (three times) with no kernel output and no error
   text on the serial console. Typed at the `grub>` prompt, `linux` loads
   the image without error (`boot` was not tried). Started with `kexec`
   from 7.0.12-aet instead, with the same kernel, initrd and command line,
   it boots normally and passes every test: the kernel is fine, starting it
   from shim/GRUB is not. Likely cause, not confirmed: its EFI stub has PE
   `SectionAlignment` 0x20 with `NX_COMPAT` set, while every kernel that
   boots from GRUB has 0x1000 (4 KiB section alignment came in v6.7).
   Not a module problem. The module has no SUSE `supported` tag; it
   loaded here (`kernel.unsupported` was 2), but SLES installs can be set
   to refuse unsupported modules.
5. **Amazon Linux 2023's kernel has no `igb`** (the host's NIC); preflight
   refused to boot it. It needs a host with a NIC the AWS kernel supports.
6. The Leap 15.6 kernel is the SLES 15 SP6 stream, not SP7.

## Test-host lessons now encoded in `target.sh preflight`

- GRUB's saved default must be the full `submenu>entry` path; a bare entry
  id silently falls back to the newest kernel.
- `/boot` must be the partition the EFI GRUB stub searches, mounted once,
  on a filesystem where GRUB can clear one-shot entries.
- The test kernel must have the disk, root and boot filesystem drivers
  (in the initrd when modular), the NIC driver, every block filesystem in
  `/etc/fstab` with the vfat NLS tables of its own defaults, and a module
  loader at its `CONFIG_MODPROBE_PATH`.
- The host may be offline: apt must resolve the packages without removals.
- A run needs the host to itself: any other session using `/sys/fs/resctrl`
  (even a shell whose working directory is inside it) breaks the unmounts.
- After a failed boot Ubuntu's GRUB shows its menu (`recordfail`); a
  console connection can stop the 30-second countdown.
- Ubuntu's boot services `grub2-common` and `grub-initrd-fallback` both
  rewrite `/boot/grub/grubenv` at boot and sometimes collide ("invalid
  environment block"); a retry succeeds and the block stays intact.

## December 2026 results (v7.3, `562efd2`)

`tests/os-matrix/run-target.sh` ran the 11 rows on 2026-12-03 (14:54 to 16:49
PST) on aet-b0, a Xeon 6960E+ Clearwater Forest system with AET (Ubuntu 26.04,
`7.0.0-14-generic` as the default kernel). Each row's kernel was booted once
with `grub-reboot`, with `rdt=perf` on the kernel command line. Saruman built
the rows from resctrl-build `562efd2`, which copies upstream resctrl v7.3;
`smoke.sh` and `conformance.sh` ran with the default `rdt=` and with
`rdt=perf`.

| Distribution | Kernel | Smoke default / perf | Conformance default / perf |
|---|---|---|---|
| Debian 13 | 6.12.118+deb13 | pass / pass | pass / pass |
| Fedora 44 | 7.3.6-200.fc44 | pass / pass | pass / pass |
| Fedora 45 | 7.3.6-300.fc45 | pass / pass | pass / pass |
| Ubuntu 26.04 | 7.0.0-44 | pass / pass | pass / pass |
| RHEL 9 | 5.14.0-741.29.1.el9_9 | pass / pass | FAIL / FAIL |
| RHEL 10 | 6.12.0-264.22.1.el10_3 | pass / pass | FAIL / FAIL |
| SLES 16 | 6.12.0-160000.41 | pass / pass | FAIL / FAIL |
| Ubuntu 24.04 | 6.8.0-151 | pass / pass | FAIL / FAIL |
| Azure Linux 3.0 | 6.6.162.1-1.azl3 | pass / pass | FAIL / FAIL (module alone) |
| SLES 16.1 | 6.12.0-160100.9 | pass / pass | FAIL / FAIL |
| Amazon Linux 2023 | 6.1.190 | not run: no `igb` driver | not run |

- **Failures:** in all six, `resctrl_tests` shows `not ok 1 MBM` and
  `not ok 2 MBA` (4 pass, 2 fail); on the five rows with a kernel resctrl, both
  runs do, for the kernel's resctrl and the module alike, "same result for every test"; the module's FAILs are 0, the kernel's
  PASSes lost are 0, and the behavioural suite has no FAIL. Azure Linux has no
  kernel resctrl, so only the module ran, with the same two failures. The
  logs show measured bandwidth outside the test's limits (RHEL 9: MBM
  difference 100%, resctrl 8462 against iMC 4220). The October runs recorded
  the same failures on those rows (note a above); what changed is the
  harness, which no longer waives them, so the verdict is FAIL instead of
  pass+.
- **Cause:** on RHEL 9, RHEL 10, SLES 16 and SLES 16.1 the iMC counts about
  half of resctrl's bandwidth; on this Clearwater Forest the channels have two
  command schedulers, and those kernels lack upstream commit `6a8a48644c4b`
  (v7.0), so their legacy `cas_count_*` events count one scheduler. Ubuntu
  24.04 (6.8) and Azure Linux 3.0 (6.6) predate Clearwater Forest uncore
  support (`b6ccddd6fe1f`, v6.13), so the selftests find no iMC counters.
  Neither is a module or host defect. The PM decided on scoped exceptions
  to the conformance verdict for these rows.
- **SLES 16.1, default mode:** the trees also differ (the kernel's resctrl
  lists 9 events with 256 RMIDs, the module 2 events with 576), because
  `target.sh` puts `rdt=perf` on the kernel command line for both modes and
  passes it to the module only in `perf` mode. In `perf` mode the trees match
  (53 entries). The PM decided to treat this as a limit of the row for
  `v1.0.0`, fixed after it.
- **Amazon Linux 2023:** not booted, as in October; the host needs a NIC the
  kernel supports. The PM accepted the gap.
- **Host:** aet-b0 was restored to `7.0.0-14-generic` with its package list
  and GRUB environment as before the run.
