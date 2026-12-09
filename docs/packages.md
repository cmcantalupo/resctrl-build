# Packages

Each native package holds the module for exactly one kernel and depends on
that kernel, because the module's kernfs comes from that kernel's source. You
build the package for your kernel in its distribution's container and install
it with the distribution's package manager. The project ships source only:
there are no prebuilt packages to download.

Rebuild after every kernel update: the new kernel needs its own package, and
the kernel's kernfs fixes reach the module only through that rebuild. Until
then, the module refuses to load into the new kernel, including through the
`weak-updates/` links that RHEL and SUSE create
([Usage](usage.md#troubleshooting)).

| Distribution | Package | Module installed in |
|---|---|---|
| RHEL 9 and 10, Fedora, Amazon Linux 2023, Azure Linux 3.0 | `kmod-resctrl-<kernel release>` | `extra/` |
| SLES and openSUSE Leap 15 and 16 | `resctrl-kmp-default`, version `<version>_k<kernel>` | `updates/` |
| Debian 13, Ubuntu 24.04 and 26.04 | `resctrl-modules-<kernel release>` (source package `resctrl-build-<kernel release>`) | `extra/` |

The module is `resctrl_compat.ko`. Packages are named after what they
install, a resctrl module, rather than after the project, so the names can
stay when the module becomes `resctrl.ko` (see
[Design](design.md#three-kinds-of-code)).

## Build a package

The host needs only Docker 23 or later. From the top of a full clone (the
package version comes from its git history), for the running kernel:

```sh
docker build -f docker/<distribution>/Dockerfile --build-arg KVER="$(uname -r)" \
    --output type=local,dest=out .
```

This works for a stock kernel of the distributions below that the
distribution's repositories still have. For any other kernel, see
[Kernels of other distributions and vendors](building.md#kernels-of-other-distributions-and-vendors).
Behind a proxy, see [Proxies](../docker/README.md#proxies) first.

| `<distribution>` | For |
|---|---|
| `rhel9`, `rhel10` | RHEL 9 and 10 |
| `fedora44`, `fedora45` | Fedora 44 and 45 |
| `amazonlinux2023` | Amazon Linux 2023 |
| `azurelinux30` | Azure Linux 3.0 |
| `sles16`, `sles161` | SLES 16 and 16.1 |
| `ubuntu2404`, `ubuntu2604` | Ubuntu 24.04 and 26.04 |
| `debian13` | Debian 13 |

`out/` then holds the binary package, the source package (`.src.rpm`, or
`.dsc` with its files), the [source tarball](#source-tarball-make-dist) and
`buildinfo-<distribution>.env`. Without `KVER` the package is for the
distribution's newest kernel. To build for a kernel that is not running,
pass its release as `uname -r` prints it on that system.

[Docker builds](../docker/README.md) describes the other targets (an install
test, and the module alone), the build arguments, proxies and the build
cache.

## Install

Install the binary package for the running kernel with the distribution's
tool:

```sh
# RHEL, Fedora, Amazon Linux (tdnf on Azure Linux)
sudo dnf install ./out/kmod-resctrl-"$(uname -r)"-*.x86_64.rpm
# SLES and openSUSE Leap
sudo zypper install --allow-unsigned-rpm \
    ./out/resctrl-kmp-default-*_k"$(uname -r | sed 's/-default$//; s/-/_/g')"-*.x86_64.rpm
# Debian and Ubuntu
sudo apt install ./out/resctrl-modules-"$(uname -r)"_*_amd64.deb
```

The packages are not signed. The commands above install them anyway; on
Fedora 45 and later, plain `rpm -i` refuses an unsigned package unless you
add `--nosignature`.

Installing runs `depmod` but does not load the module. Continue with
[Usage](usage.md): `sudo modprobe resctrl_compat` loads it. The modules are
not signed; with Secure Boot see [Usage](usage.md#secure-boot).

Each kernel needs its own package. After a kernel update, build and install
the package for the new kernel; the package for the old one stays until you
remove it.

## Remove

Unload the module first (see [Usage](usage.md#load-mount-and-unload)), then:

```sh
sudo dnf remove kmod-resctrl-"$(uname -r)"          # RHEL, Fedora, Amazon Linux
sudo apt remove resctrl-modules-"$(uname -r)"       # Debian and Ubuntu
rpm -q resctrl-kmp-default                          # SUSE: list the installed versions,
sudo rpm -e resctrl-kmp-default-<version>-<release> #       then remove one
```

## What a package contains

- The module, under `/lib/modules/<kernel release>/` (`/usr/lib/modules/...`
  where the distribution uses that), in `extra/` or `updates/` as in the
  table above.
- A documentation directory that names the kernel, with the project README and:
  - `PROVENANCE`: the resctrl-build commit, the resctrl source, the kernfs
    source package and version (`kernfs-source:`), and the pending patches
    applied;
  - `BUILDINFO`: the kernel and devel packages, compiler and container image
    used.

Every file a package installs is under a path that names its kernel, so
packages for several kernels can be installed side by side.

## Versions and releases

Versions are `X.Y.Z` for a `vX.Y.Z` release tag and `X.Y.Z~rcN` for a `vX.Y.Z-rcN`
release candidate tag. Other commits get `<last release or 0>+git<commit date>.<commits
since>.g<commit>`, with `.dirty` appended for a tree with uncommitted changes
([packaging/version.sh](../packaging/version.sh)). Snapshots therefore sort
after the last release (or RC) and before the next one. A Docker build from a
shallow clone or a source archive needs the version as the
`RESCTRL_BUILD_VERSION` build argument.

The rules for version numbers, tags and releases are in
[Releasing](releasing.md); [Support](support.md) lists the supported
distributions.

### Releases

A `vX.Y.Z` release holds only GitHub's source archive of the tag. Its Docker
build needs the version, since the archive has no git history:

```sh
tar xf resctrl-build-1.2.3.tar.gz && cd resctrl-build-1.2.3
docker build -f docker/<distribution>/Dockerfile --build-arg KVER="$(uname -r)" \
    --build-arg RESCTRL_BUILD_VERSION=1.2.3 --output type=local,dest=out .
```

To update, pull the newer source (`git pull`, or a newer release) and build
again. CI builds and install-tests the packages of every distribution with
the same Dockerfiles and keeps none of them
(see [CI and releases](ci.md#packages)).

## Source tarball (`make dist`)

`make dist` writes `resctrl-build-<version>.tar.gz`: the tree plus the
synchronized sources and their state, and a `PROVENANCE` file. The tarball
builds with `make AUTO_SYNC=0` and needs no network, Linux checkout or kernel
source. Its kernfs matches only the kernel release it was synchronized for.
`DIST_DIR` sets where it goes, `RESCTRL_BUILD_VERSION` its version (see
[Building](building.md#variables)).

The Dockerfiles build every package from such a tarball, with the recipes in
[packaging/](../packaging/) ([build-package.sh](../packaging/build-package.sh)).
Their `install-test` target then installs and removes the package in a fresh
container of the same image ([install-test.sh](../packaging/install-test.sh)).
It also checks the package's file modes and owners and the module's strings
(see [CI and releases](ci.md#packages)).
[Contributing](../CONTRIBUTING.md#build-and-validation) has a loop that does
the same for every distribution.
