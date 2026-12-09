# Status and tested targets

resctrl-build `v1.0.0`: its module loads and mounts on
the targets below. On the four rows that passed the v7.3 runtime tests, the
conformance checks pass. On six rows the kernel's MBM and MBA selftests fail:
on the kernel's own resctrl and on the module for five rows, and on the module
alone for Azure Linux 3.0, which has no kernel resctrl to compare with.
[Usage](usage.md#differences-from-the-kernels-resctrl) lists how the module
differs from the kernel's resctrl.

## Tested targets

### Upstream resctrl v7.3 (`562efd2`)

resctrl-build `562efd2` copies upstream resctrl v7.3, the default
`LINUX_REV`. It was built and tested on 2026-12-03:

- **Builds:** each of the 11 rows built with its `install-test` target and
  its default target, and two forced module builds, 13 of 13. `make test`: 499
  tests, OK (1 skipped).
- **Runtime:** `tests/os-matrix/run-target.sh` booted each row's kernel on
  aet-b0, a Clearwater Forest system with AET (see
  [OS matrix results](os-matrix-results.md#december-2026-results-v73-562efd2)).
  The table gives the results with the default `rdt=` and with `rdt=perf`.

| Distribution | Kernel | Smoke | Conformance |
|---|---|---|---|
| Debian 13 | 6.12.118+deb13 | pass | pass |
| Fedora 44 | 7.3.6-200.fc44 | pass | pass |
| Fedora 45 | 7.3.6-300.fc45 | pass | pass |
| Ubuntu 26.04 | 7.0.0-44 | pass | pass |
| RHEL 9 | 5.14.0-741.29.1.el9_9 | pass | MBM and MBA selftests fail |
| RHEL 10 | 6.12.0-264.22.1.el10_3 | pass | MBM and MBA selftests fail |
| SLES 16 | 6.12.0-160000.41 | pass | MBM and MBA selftests fail |
| Ubuntu 24.04 | 6.8.0-151 | pass | MBM and MBA selftests fail |
| Azure Linux 3.0 | 6.6.162.1-1.azl3 | pass | MBM and MBA selftests fail (no kernel resctrl; the module alone) |
| SLES 16.1 | 6.12.0-160100.9 | pass | MBM and MBA selftests fail; default mode also fails tree parity (see below) |
| Amazon Linux 2023 | 6.1.190 | not run | not run (no `igb` driver on the test host) |

Ubuntu 26.04 with the stock `7.0.0-14-generic` kernel on aet-b0 also passed
smoke (the default module and the task-map module) and conformance with
`rdt=perf`.

On the six failing rows:

- On five of the rows (RHEL 9, RHEL 10, SLES 16, Ubuntu 24.04 and SLES 16.1)
  both runs of the selftests show MBM and MBA failing, 4 passing and 2
  failing, on the kernel's resctrl and on the module, with the same result per
  test. Azure Linux 3.0 has no kernel resctrl, so only the module ran, with the
  same two failures and no kernel baseline to compare with. The module's own behavioural suite has no failure. The cause found
  is in the host and the kernels, not the module: the memory-controller
  counters those selftests read are halved or absent on these kernels on
  Clearwater Forest. The PM decided on scoped exceptions to the conformance
  verdict for these rows. They are the basis on which the five failing
  rows that [Support](support.md#distributions) lists as Supported keep that
  tier; the exception for Azure Linux 3.0 rests on the cause alone, because it
  has no kernel baseline. SLES 16.1 is Build-tested.
- On SLES 16.1 in default mode, the test host's boot line has `rdt=perf`,
  which the kernel's resctrl follows and the module (loaded without it) does
  not, so the trees differ (the kernel's resctrl lists 9 events with 256
  RMIDs, the module 2 events with 576). In `rdt=perf` mode the trees match.
  This is a limit of the test harness on that row for `v1.0.0`, to be
  fixed after it.
- Amazon Linux 2023 stays unrun on hardware, as in October.

These results qualify upstream v7.3 on the four passing rows, and, with the
scoped exceptions, on the Supported rows that fail the MBM and MBA selftests.
They don't qualify the temporary DMR patch, and they don't cover those rows
beyond what the table states.

### Upstream resctrl v7.2-rc6 (October 2026)

The results in the next table use upstream resctrl at `0d8395707651`
(v7.2-rc6), whose copied files equal `v7.2`'s. They don't qualify the default
`LINUX_REV`, `v7.3`. The distribution kernels were built and tested by
`tests/os-matrix` on a Clearwater Forest system (see
[OS matrix results](os-matrix-results.md)). These results do not qualify the
temporary DMR patch.

| Target kernel | kernfs revision | AET via | Result |
|---|---|---|---|
| 7.0.12 | `v7.0` | PMT API | pass |
| 6.19-rc1 (Skylake-X, no AET) | `v6.19-rc1` | — | pass |
| Ubuntu 26.04 7.0.0-38 | `v7.0` | PMT API | pass |
| Fedora 43 7.2.9-100 | `v7.2` | PMT API | pass |
| RHEL 10 6.12.0-211 | `v6.12` | PMT API | pass |
| RHEL 9 5.14.0-687 | distribution source | PMT API | pass |
| SLES 16 6.12.0-160000.38 | `v6.12` | PCI DVSEC | pass |
| Debian 13 6.12.111 | `v6.12` | PCI DVSEC | pass, one selftest flake |
| Azure Linux 3.0 6.6.157 | `v6.6` | PCI DVSEC | pass, no kernel resctrl to compare with |
| Ubuntu 24.04 6.8.0-146 | `v6.8` | PCI DVSEC | pass |
| SLES 15 SP6 6.4.0-150600.23.103 | distribution source | PCI DVSEC | pass, started with kexec (the test host's GRUB does not start it) |
| Amazon Linux 2023 6.1.180 | `v6.1` | — | builds; not booted (no driver for the test host's NIC) |

[Support](support.md#distributions) gives each distribution's support tier.

Pass means `tests/smoke.sh` and `tests/conformance.sh` pass, with the
default `rdt=` and, on the AET system, with `rdt=perf`. See
[Testing](testing.md#live-tests).

Linux 5.11 builds, but has not been loaded or tested on hardware (see
[Building](building.md#linux-511-compatibility)).

## Verified

Verified on a Clearwater Forest system (one socket, AET), a dual-socket
Clearwater Forest system (AET through PCI DVSEC, RHEL, kernel 7.0.0, 576 CPUs)
and a Skylake-X system (two sockets), and on the distribution kernels in the
table above:
the layout matches the kernel's resctrl, the selftests give the same result
per test on both filesystems, and task moves and AET energy attribution
work. AET through PCI DVSEC works on 6.4, 6.6, 6.8 and 6.12 kernels that lack
the PMT feature-group API, and forced (`FORCE_PMT_DVSEC=1`) gives the same
results as the API on 7.0.12.

## Reviewed

An independent security review of `compat/` and `patches/` is complete; each
finding is fixed or declined with a recorded reason. [Security](security.md)
lists the remaining limits.

## Not yet done

- **Diamond Rapids** hardware validation. The PCI fallback uses fixed RMID counts, not firmware
  capacity discovery.
- **AET consumers end to end**, such as exporters and dashboards, on the
  module.
- **Robustness:** CPU hotplug alongside the kernel's resctrl, SELinux and
  context-switch overhead; telemetry device removal while AET is in use. Leak
  and fault-injection results (KASAN, lockdep, kmemleak and failslab on a
  7.0.12 debug kernel: 200 reload cycles, and `fail-nth` on load, unload and
  mount) exist, with no leak and no state left by a failed load; they don't
  cover other kernels or `FORCE_TASK_MAP=1` mounts and unloads. They were run
  again on `562efd2` on 2026-12-05 (default and task-map modules, 200 reload
  cycles each, and the four `fail-nth` sweeps): no lock, KASAN or kmemleak
  report, no oops and nothing left behind. The sweeps flagged one or two
  iterations each of kernel-log noise, from core kernel notifiers and one
  `WARN_ON_ONCE` in unmodified upstream code.
- **Two builds loading at once:** two builds with different `RESCTRL_MODNAME`s
  loaded at the same moment can leave the kernel's built-in `resctrl` type
  unregistered until reboot, because nothing serializes their hide, init and
  restore steps. It needs root, loading two builds together, and has no
  memory-safety effect. A guard that all builds share is open.
- **Fallback task map:** late setters and address reuse are handled (the
  entry is erased when the task is reaped, and not recorded for a zombie), and a
  `tasks` write fails with `-ENOMEM` instead of reporting a move that did not
  happen. Still open: an allocation failure in the new-task probe leaves the
  child in the default group, and there is no live concurrency or exec
  qualification.
- **Fork during group removal:** the `task_newtask` probe copies the
  parent's IDs again under the module's private `tasklist_lock`, so a child that
  joins the task list after the walk gets the parent's new group (patch 0006,
  [Fork and group removal](design.md#fork-and-group-removal)). Checked on CWF
  with kernel 7.0.0-aet, the native task fields and the earlier
  `sched_process_fork` probe: 8 forkers in a monitor
  group, one `rmdir`, then a count of tasks in new groups. 0 of 100 runs left a
  stray with 400,000 VMAs for each forker (100 of 100 before the change) and 0
  of 100 with the plain reproducer. Fork and context-switch benchmarks showed
  no change beyond run-to-run drift. Still open: the XArray variant (compiled in the unit tests only,
  not run on a kernel without the task fields), and fork latency while a walk
  runs. A `tasks` write that moves the new task before the probe runs is kept
  (patch 0009); that is tested with mocks only.
- **Sub-NUMA Clustering before kernel 7.0:** those kernels don't keep SRAT's
  count of CPU nodes, so the module counts the nodes of the present CPUs. A boot
  that leaves an SNC node without a present CPU (`nr_cpus=`) runs as without SNC,
  as those kernels' own resctrl does. Counting the nodes from SRAT in the module
  is open ([usage](usage.md#differences-from-the-kernels-resctrl)).
- **Test hosts:** Amazon Linux 2023 on hardware; SLES 15 SP6
  from the test host's GRUB.
- **The selftests' iMC fix** upstream, and MBM/MBA requalification. On the
  six rows listed above the MBM and MBA selftests fail with v7.3 as well.
- **Distribution:** the project ships source only; users build packages
  for their kernel. Not done: module
  signing (users sign with their own key, [Secure Boot](usage.md#secure-boot);
  the procedure isn't tested on a Secure Boot host), and DKMS packages that
  rebuild after kernel updates.
  The [support tiers](support.md) and [release policy](releasing.md) are written
  down.
