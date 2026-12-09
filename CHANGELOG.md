# Changelog

All notable user-visible changes are listed here, in the
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) format. Versions
follow the rules in [Releasing](docs/releasing.md#versioning).

## [Unreleased]

## [1.0.0] - 2026-12-10

First release, `v1.0.0`.

### Added

- The upstream resctrl copy is Linux v7.3, which includes the fixes for
  CVE-2026-93099 and CVE-2026-93100.
- A loadable module, `resctrl_compat`, that builds upstream Linux resctrl for
  unchanged distribution kernels of 5.14 or later, with Intel Application
  Energy Telemetry (AET) on Clearwater Forest and a PCI DVSEC fallback for
  kernels without the PMT feature-group API.
- Native packages (RPM, SUSE KMP and `.deb`) built with one `docker build`
  per distribution, with an install test, for the rows in
  [Support](docs/support.md).
- The kernfs the module uses comes from the distribution's own source for the
  target kernel.
- Temporary upstream backports in `patches/pending/`, including the Diamond
  Rapids AET patch.
- Release candidate tags `vX.Y.Z-rcN` with the package version `X.Y.Z~rcN`.
- [Support](docs/support.md) and [Releasing](docs/releasing.md) policy pages.
- A security guide, [SECURITY.md](SECURITY.md) and the module's security
  documentation.
- The default base images are pinned by digest, and `make sync` fails if the
  default `LINUX_REV` resolves to a commit other than the Makefile's
  `LINUX_COMMIT`. `scripts/update-base-images.sh` refreshes the digests.
- The module refuses to load into a kernel release other than the one it was
  built for, including through the `weak-updates/` links of RHEL and SUSE.
- New tasks, io_uring and vhost workers included, start in the group of the
  task that creates them, as with the kernel's resctrl, even while that group
  is removed.
- An Analysis workflow: CodeQL (Python and the workflows) and ShellCheck run on
  every pull request and push, and CodeQL's alerts go to Code Scanning. CI no
  longer uploads the packages it builds; the project ships source only ([CI and releases](docs/ci.md#static-analysis)).

### Fixed

- On kernels without the task fields (the `azurelinux30` and `amazonlinux2023`
  rows) and in `FORCE_TASK_MAP=1` builds, the module's task map takes its lock
  with interrupts disabled. The lock is also taken when a task is reaped,
  from an RCU callback.
- The `sles161` row's `module` target builds with `W=1` again: it now passes
  `KERNELDOC`, which the SLES 16.1 kernel's build tree uses but doesn't set.
- The module's `compat/` files no longer redefine `pr_fmt` without an
  `#undef`, which warned in `W=1` builds. No behavior change.
- Fixes from the independent security review of `compat/` and `patches/`:
  - Kernels before 7.0 no longer take memory-only (CXL) NUMA nodes for
    Sub-NUMA Clustering.
  - A failed kernfs lock allocation fails the module load instead of oopsing.
  - The module hides only the kernel's built-in `resctrl` type, never one that
    another build of the module (another `RESCTRL_MODNAME`) registered.
  - The module refuses to load on real-time (`PREEMPT_RT`) kernels.
  - The PCI DVSEC provider skips untrusted (external) PCI devices, ends a
    capability walk that cycles instead of looping, and takes each telemetry
    region's package from its device's NUMA node, when the node's CPUs share
    one, instead of the PCI bus number.
  - With the task map, a reservation re-checks for a reaped task, and a
    `tasks` write reserves memory only after its permission check.
- A `tasks` write that moves a new task before the module's `task_newtask`
  probe runs is kept. The probe used to replace it with the parent's group.
