# Support

What resctrl-build supports, for which kernels, and when to use the kernel's
own resctrl instead. This is not a commercial support commitment.
[Status](status.md) has the results behind the
tiers, and [Releasing](releasing.md) the rules for versions and releases.

## Tiers

| Tier | Meaning |
|---|---|
| Supported | CI coverage follows the [path and event selection rules](ci.md#which-checks-a-change-selects); release tags build and install-test every row. It is qualified on hardware (Clearwater Forest) for every minor release: smoke and conformance tests, with the default `rdt=` and with `rdt=perf`. A scoped exception for the kernel selftests MBM and MBA (the [Status](status.md#tested-targets) page names the rows) counts as qualified. Bugs are triaged and fixed in a later release. |
| Build-tested | CI builds and install-tests it, but it is not loaded on hardware, or not yet qualified. |
| Unsupported | Anything else that builds with `make`: other kernels of 5.14 or later, self-built kernels, Linux 5.11, Ubuntu HWE kernels, new minors that are not yet qualified, and Diamond Rapids AET until it is validated. Reports are welcome, but no fix is promised. Real-time (`PREEMPT_RT`) kernels build, but the module refuses to load on them. |

## Distributions

One row per [Dockerfile](../docker/README.md). The kernel is the one the row's
distribution ships; a build downloads that kernel's packages.

| Row | Distribution release | Kernel line | Tier | Notes |
|---|---|---|---|---|
| `rhel9` | RHEL 9 (built on Rocky 9) | 5.14 | Supported | MBM/MBA selftest exception |
| `rhel10` | RHEL 10 (built on Rocky 10) | 6.12 | Supported | MBM/MBA selftest exception |
| `ubuntu2404` | Ubuntu 24.04, GA kernel | 6.8 | Supported | MBM/MBA selftest exception; HWE kernels are Unsupported |
| `ubuntu2604` | Ubuntu 26.04 | 7.0 | Supported | |
| `sles16` | SLES 16 (built on Leap 16.0) | 6.12 | Supported | MBM/MBA selftest exception |
| `sles161` | SLES 16.1 (built on Leap 16.1) | 6.12 | Build-tested | Until qualified on hardware |
| `debian13` | Debian 13 | 6.12 | Supported | |
| `fedora44` | Fedora 44 | current | Build-tested | Until qualified on hardware |
| `fedora45` | Fedora 45 | current | Build-tested | Until qualified on hardware |
| `azurelinux30` | Azure Linux 3.0 | 6.6 | Supported | MBM/MBA selftest exception; module alone, no kernel resctrl baseline |
| `amazonlinux2023` | Amazon Linux 2023 | 6.1 | Build-tested | Not booted on the test host |

The rows are defined in [packaging/targets.sh](../packaging/targets.sh); the
exact kernels tested are in [Status](status.md#tested-targets). The
distribution's vendor sets the end of its own support, and the end dates are
not recorded here yet.

A module built on a clone of a distribution (Rocky for RHEL, Leap for SLES) is
checked against that clone's kernel packages, not the vendor's. The support
level above holds for the vendor's kernel only where [Status](status.md) lists
a result for it.

### New kernels and lifecycle

- Errata and z-stream kernels of a Supported release are covered once CI
  builds them.
- A new minor release, a service pack or an Ubuntu HWE kernel is Unsupported,
  or Build-tested if it has a row, until it is qualified on hardware.
- A distribution release stays on the list until the vendor's general
  (standard) support ends, not its extended support. It is dropped in the next
  minor version, and the CHANGELOG announces the drop one release earlier.
- The **minimum kernel** is the oldest kernel of a Supported release (5.14
  today). It is raised only when that release leaves the list, in a minor
  version.
- Real-time kernels are not supported in v1.0.0: the module refuses to load
  on a `PREEMPT_RT` kernel. Before Linux 7.0, tracepoint probes run with
  preemption disabled, and the fork probe's locks sleep on those kernels.

## Scope

In scope: upstream resctrl on Intel x86-64, with AET as the main feature.
Claims are limited to what the test suites cover:

- the kernel's resctrl selftests (CAT, CMT, MBM, MBA);
- tree parity with the kernel's resctrl, apart from the upstream-only
  additions `mbm_assign_mode` and `PERF_PKG_MON`;
- the behavior tests in `tests/pytests/test_features.py`;
- AET energy and perf events on Clearwater Forest.

Out of scope: AMD and Arm, pseudo-locking, `/proc/<pid>/cpu_resctrl_groups`,
real-time kernels and guest VMs.

### Experimental features

Opt-in experimental features are planned for a later version; none are
implemented in this tree (see [Experimental features](security.md#experimental-features)).
When introduced, they must be source-only opt-ins, disabled by default in
release packages and Dockerfiles, and outside the support tiers and step-aside promise.

## Do you need resctrl-build?

Check whether the kernel's own resctrl already provides AET on this CPU,
before you load the module:

```sh
if mountpoint -q /sys/fs/resctrl; then
    cat /sys/fs/resctrl/info/PERF_PKG_MON/mon_features   # present: the kernel already has AET
else
    sudo mount -t resctrl resctrl /sys/fs/resctrl && {
        cat /sys/fs/resctrl/info/PERF_PKG_MON/mon_features
        sudo umount /sys/fs/resctrl
    }
fi
```

If `info/PERF_PKG_MON` exists, use the kernel's resctrl. Load resctrl-build
only for a newer upstream feature that the kernel lacks. While the module is
loaded, it replaces the distribution's own resctrl.

A default build adds upstream interfaces, not private resctrl-build APIs. Once
the kernel provides all upstream features your consumers require, you can
unload the module and use the kernel's resctrl with the same consumer APIs.
Experimental features are excluded. The documented
[differences](usage.md#differences-from-the-kernels-resctrl) shrink when you
switch back.

When a Supported release's kernel gains AET, its row stays Supported, for older
minors and for newer upstream features. When every Supported kernel provides
what resctrl-build carries, or all remaining Supported targets can use modular
upstream resctrl without the compatibility layer, the compatibility code retires.
