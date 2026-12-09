# resctrl-build

Build future versions of resctrl to run on production Linux.

resctrl-build builds current upstream Linux **resctrl**, including Intel
**Application Energy Telemetry (AET)**, as a loadable module for the
distribution kernel you already have. You do not need to rebuild or replace
the kernel.

> **Status: `v1.0.0`.** It builds resctrl from Linux
> v7.3 for the 11 distribution rows in [Support](docs/support.md#distributions).
> The runtime tests on a Clearwater Forest system (AET) qualify v7.3 on four
> of the 11 distribution rows (Debian 13, Fedora 44, Fedora 45 and Ubuntu
> 26.04); on six rows the kernel's MBM and MBA selftests fail (on both
> filesystems for five rows, and on the module alone for Azure Linux 3.0).
> Amazon Linux 2023 was not booted ([Status](docs/status.md#tested-targets)).
> Intel x86-64 only. [Support](docs/support.md)
> defines what is supported, and [Releasing](docs/releasing.md) how versions
> and releases work.

## Why resctrl-build?

The resctrl filesystem (`/sys/fs/resctrl`) is the Linux interface to Intel
Resource Director Technology. You use it to allocate and monitor cache and
memory bandwidth for groups of tasks. With AET it also reports per-group
**energy** and **activity**, which lets you attribute power to individual
workloads, containers or VMs.

New resctrl features reach upstream Linux first. Distribution kernels often
lag by several releases. AET, for example, arrived in Linux v7.0, while
RHEL 9 ships 5.14 and Ubuntu 24.04 ships 6.8. resctrl-build closes that gap:

- **Current upstream resctrl on existing kernels.** It is built from a pinned
  upstream Linux revision and runs on kernels as old as 5.14 (RHEL 9) and
  6.4 (SLES 15 SP6).
- **Drop-in replacement.** While loaded it registers as the `resctrl`
  filesystem type, so `mount -t resctrl` and existing tools work unchanged.
  Unloading it restores the kernel's own resctrl.
- **AET without a new PMT driver.** On kernels without the PMT feature-group
  API, it finds Clearwater Forest and Diamond Rapids telemetry through PCI
  DVSEC itself.
- **Native packages** (RPM, SUSE KMP and `.deb`) for RHEL, Fedora, SLES,
  Debian, Ubuntu, Azure Linux and Amazon Linux, built from source with one
  `docker build`.

## Scope

resctrl-build is a backport of upstream resctrl as a whole, not an AET-only
tool. AET is the focus of the testing, because it is what distribution
kernels lack most.

- **In scope:** all of the pinned upstream resctrl on Intel x86-64: cache and
  memory-bandwidth allocation and monitoring, and AET. The module does not
  refuse to load on hardware without AET.
- **What is tested:** the kernel's resctrl selftests (allocation and
  monitoring) on the [tested distributions](#tested-distributions), plus AET
  on Clearwater Forest. No other feature is tested on its own, and Diamond
  Rapids has not been run on hardware ([Status](docs/status.md)).
- **Out of scope:** AMD and other architectures. The module fails to load on a
  non-Intel CPU.

## Tested distributions

Tested with upstream resctrl v7.2-rc6 on Clearwater Forest (AET) and
Skylake-X:

| Distribution | Kernel | AET discovery |
|---|---|---|
| Ubuntu 26.04 / 24.04 | 7.0 / 6.8 | PMT API / PCI DVSEC |
| Fedora 43 | 7.2 | PMT API |
| RHEL 10 / RHEL 9 | 6.12 / 5.14 | PMT API |
| SLES 16 / SLES 15 SP6 | 6.12 / 6.4 | PCI DVSEC |
| Debian 13 | 6.12 | PCI DVSEC |
| Azure Linux 3.0 | 6.6 | PCI DVSEC |
| Amazon Linux 2023 | 6.1 | build only |

[Status](docs/status.md) has the exact kernels, results and known gaps.
[Support](docs/support.md) lists the support tier of each distribution.

## Quick start

Choose the build by kernel:

- **A stock kernel of a [tested distribution](#tested-distributions)** that
  its repositories still have: build a package with Docker. The build
  downloads that kernel's packages from the distribution, so it can't build
  for a kernel from anywhere else (`no kernel package <release>`).
- **Any other kernel**, such as another distribution's or vendor's kernel, a
  cloud or BKC kernel, or your own: build the module with make, preferably in
  a container of the kernel's own distribution
  ([Kernels of other distributions and vendors](docs/building.md#kernels-of-other-distributions-and-vendors)).

Behind a proxy, configure Docker first ([Proxies](docker/README.md#proxies)).

### Build a package with Docker

With only Docker 23 or later on the host, build the native package for the
running kernel in its distribution's container, then install it. For
example, on RHEL 9:

```sh
git clone https://github.com/intel/resctrl-build.git
cd resctrl-build
docker build -f docker/rhel9/Dockerfile --build-arg KVER="$(uname -r)" \
    --output type=local,dest=out .
sudo dnf install ./out/kmod-resctrl-"$(uname -r)"-*.x86_64.rpm
```

There is a Dockerfile for each distribution in [docker/](docker/README.md).
[Packages](docs/packages.md) has the install commands for SUSE, Debian and
Ubuntu.

### Or build the module with make

With the running kernel's build tree (headers and `Module.symvers`), `make`,
`git`, `patch`, Python 3.6 or later and `flock`, get the kernel's own source
for the module's private kernfs, then build:

```sh
scripts/fetch-kernfs.sh apt "$(uname -r)"   # dnf, tdnf or zypper on other distributions
make
```

The first build fetches only the upstream resctrl files it needs, and writes
`resctrl_compat.ko` for the running kernel. Without the kernel's source,
`make` stops and prints the command that gets it. See
[Building](docs/building.md) for other kernels, offline builds and every
option.

### Load and use

```sh
sudo umount /sys/fs/resctrl            # only if the kernel's resctrl is mounted
sudo modprobe resctrl_compat           # or, after make: sudo insmod resctrl_compat.ko
sudo mount -t resctrl resctrl /sys/fs/resctrl
cat /sys/fs/resctrl/info/PERF_PKG_MON/mon_features    # AET events, if present
# ... use /sys/fs/resctrl as usual ...
sudo umount /sys/fs/resctrl
sudo modprobe -r resctrl_compat        # the kernel's resctrl type is back
```

The module takes the kernel's `rdt=` options as a parameter. For example,
`rdt=perf` also enables the AET perf events on Clearwater Forest. The module
is named `resctrl_compat` so that it is not mistaken for the kernel's own
resctrl. [Usage](docs/usage.md) covers options, checks, Secure Boot, the
differences from the kernel's resctrl, and troubleshooting.

## Documentation

| If you want to… | Read |
|---|---|
| Install and run the module | [Packages](docs/packages.md), [Usage](docs/usage.md) |
| Build it yourself or for another kernel | [Building](docs/building.md), [Docker builds](docker/README.md) |
| Know what has been tested and what is missing | [Status](docs/status.md) |
| Know what is supported, and when you do not need it | [Support](docs/support.md) |
| Understand how it works | [Design](docs/design.md), [DMR AET fallback](docs/dmr-aet.md) |
| Assess its security, or report a vulnerability | [Security guide](docs/security.md), [SECURITY.md](SECURITY.md) |
| Contribute or run the tests | [CONTRIBUTING.md](CONTRIBUTING.md), [Testing](docs/testing.md) |
| Maintain CI and releases | [CI and releases](docs/ci.md), [Releasing](docs/releasing.md) |

The [documentation index](docs/README.md) lists every page.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for issue reporting, source and
compatibility conventions, and build and test expectations for pull requests.
Everyone who takes part in the project follows the
[Code of Conduct](CODE_OF_CONDUCT.md).

## License

GPL-2.0, as marked by the SPDX header in each source file. The full license
text is in [LICENSE](LICENSE). The files under `upstream/` and
`compat/include/` come from the Linux kernel.
