# Building from source

This page is for building the module with `make`, on the target system or
for another kernel. To build a distribution package without installing a
toolchain, use [Docker](../docker/README.md) instead (see
[Packages](packages.md)).

## Requirements

- The target kernel's build tree, with its headers and `Module.symvers`: the
  distribution's kernel devel or headers package for that exact kernel
  release.
- The compiler the target kernel was built with. A container of the target
  distribution works when the host's compiler differs.
- `make`, `git`, `patch`, Python 3.6 or later and `flock` (util-linux).
- Network access for the first build, unless you supply the sources locally
  (see [Offline builds](#offline-builds)).
- The target kernel's own source, for the module's private kernfs: on a
  distribution kernel its source package, which
  [scripts/fetch-kernfs.sh](../scripts/fetch-kernfs.sh) gets; on a self-built
  kernel its source tree (see [Source selection](#source-selection)).

## Build for the running kernel

In the repository root, get the running kernel's source, then build:

```sh
scripts/fetch-kernfs.sh apt "$(uname -r)"   # or dnf, tdnf, zypper: see Source selection
make
```

This builds `resctrl_compat.ko` for the running kernel. The first `make`
selects the upstream resctrl sources, fetches only the files it needs, and
synchronizes them into `upstream/`, with kernfs from the kernel's source.
Later builds reuse them. Without the kernel's source, `make` stops and prints
the `scripts/fetch-kernfs.sh` command for it. Load the module as described in
[Usage](usage.md).

`make help` lists every variable and its value, the sources make would select
now, and the last synchronized ones.

## Build for another kernel

Point `KDIR` at that kernel's build tree:

```sh
make sync KDIR=/lib/modules/6.8.0-146-generic/build
make KDIR=/lib/modules/6.8.0-146-generic/build
```

The private kernfs must come from the target kernel's source (see
[Source selection](#source-selection)). `make sync` selects it for the new
`KDIR`; a plain `make` with a changed `KDIR` keeps the last selection and
only warns when it does not fit (see [Synchronization](#synchronization)).

## Kernels of other distributions and vendors

No [Dockerfile](../docker/README.md) can build for these kernels: another
distribution's or vendor's kernel, a cloud or BKC kernel. Build with make in a
container of the kernel's own distribution and release. The container has
the compiler the kernel was built with (`CONFIG_CC_VERSION_TEXT` in
`KDIR/include/config/auto.conf`) and a devel package whose host tools run. On
a host of another distribution, the devel package's prebuilt
`scripts/mod/modpost` and `tools/objtool/objtool` can need a newer C library
than the host has, and the host's compiler can differ from the kernel's.

As for every kernel, kernfs comes from the kernel's own source (see
[Source selection](#source-selection)). Extract `fs/kernfs/` and
`include/linux/kernfs.h` from the source package of exactly this release,
and pass the directory as `KERNFS_REV`. `KERNFS_REV=v<x.y>` (upstream) is for
development only.

For example, for the Anolis OS 23 kernel `6.6.102-7.an23`, whose source RPM
holds one patched `linux-*.tar.xz` as RHEL's does, from the top of a clone:

```sh
docker run --rm -e http_proxy -e https_proxy -e no_proxy \
    -v "$PWD:/src:ro" -v "$PWD/out:/out" openanolis/anolisos:23 bash -euc '
  KREL=6.6.102-7.an23
  dnf -y install gcc make bc bison flex elfutils-libelf-devel openssl-devel perl python3 \
      git-core patch cpio diffutils findutils xz tar util-linux dnf-plugins-core "kernel-devel-$KREL"
  mkdir -p /w/kernfs && cd /w
  dnf download --source "kernel-$KREL"
  rpm2cpio "kernel-$KREL.src.rpm" | cpio -idm "linux-*.tar.*"
  tar -xf linux-*.tar.* -C /w/kernfs --strip-components=1 \
      --wildcards "*/fs/kernfs/*" "*/include/linux/kernfs.h"
  git config --global --add safe.directory "*"
  git clone -q /src /w/rb && cd /w/rb
  make sync KDIR=/usr/src/kernels/$KREL.x86_64 KERNFS_REV=/w/kernfs
  make KDIR=/usr/src/kernels/$KREL.x86_64 KERNFS_REV=/w/kernfs
  cp resctrl_compat.ko /out/'
modinfo -F vermagic out/resctrl_compat.ko | cut -d ' ' -f 1   # must match uname -r on the target
```

The clone inside the container leaves the host's tree as it was. For another
distribution's kernel, change the image, the package manager and the paths.
If its source package applies the distribution's patches in `%prep`, as
Fedora's and Amazon Linux's do, prepare the tree with `rpmbuild -bp` and take
kernfs from it. Then load the module as described in [Usage](usage.md).
Packages and their install test exist only for the Dockerfiles'
distributions.

## Make targets

| Target | Does |
|---|---|
| `all` (default) | Synchronizes the sources if needed, then builds the module |
| `sync` | Synchronizes the sources, always, without building |
| `dist` | Writes the [source tarball](packages.md#source-tarball-make-dist) |
| `clean` | Removes build output; keeps `upstream/` and the source cache |
| `test` | Runs the unprivileged unit suite (see [Testing](testing.md#unit-tests)). `test-source-sync` is an alias. |
| `help` | Lists variables, and the selected and last synchronized sources |

## Variables

Set variables on the make command line, e.g. `make KDIR=...`.

| Variable | Default | Purpose |
|---|---|---|
| `KDIR` | `/lib/modules/$(uname -r)/build` | Build tree of the target kernel. Set it to build for another kernel. |
| `LINUX_REV` | `v7.3` | resctrl source: a release tag or full commit hash. |
| `LINUX_COMMIT` | the commit of `v7.3` | The commit the default `LINUX_REV` must resolve to; `make sync` fails on another one. Not checked when you set `LINUX_REV`, unless you set this too. |
| `KERNFS_REV` | the target kernel's source | kernfs source: a directory with `fs/kernfs` and `include/linux/kernfs.h`, or a Linux revision (development only). See [Source selection](#source-selection). |
| `LINUX` | empty | Local Linux git checkout to read revisions from instead of the source cache. |
| `LINUX_URL` | `https://github.com/torvalds/linux.git` | Remote for the source cache. |
| `SOURCE_CACHE` | `.cache` | Fetched revisions and extracted distribution kernfs. |
| `AUTO_SYNC` | `1` | `0`: never synchronize implicitly. |
| `RESCTRL_MODNAME` | `resctrl_compat` | The module name, a C identifier. Its log prefix, debugfs directory, trace system and slab caches follow it; see [Design](design.md#naming). |
| `FORCE_TASK_MAP` | `0` | `1`: XArray task storage even when `task_struct` has the fields. |
| `FORCE_PMT_DVSEC` | `0` | `1`: PCI DVSEC discovery even when the kernel has the PMT feature-group API, so that path can be tested on any AET system. |
| `STUBS` | `1` | `0`: leave out the replacements for unexported symbols. The module then does not link, which is how `scripts/census-build.sh` and `scripts/census-undef.sh` list the kernel symbols resctrl needs. |
| `PYTHON` | `python3` | Interpreter for the selection, sync and source-state scripts. |
| `RESCTRL_BUILD_VERSION` | from git | `make dist`: the tarball version, see [Packages](packages.md). |
| `DIST_DIR` | this directory | `make dist`: where the tarball goes. |

`FORCE_TASK_MAP`, `FORCE_PMT_DVSEC` and the Linux-revision form of
`KERNFS_REV` are development switches, not for production. A `KERNFS_REV`
directory containing the target kernel's own kernfs source is supported.

## Source selection

resctrl comes from `LINUX_REV`. kernfs must come from the target kernel's
own source: its VFS interfaces change between releases and distributions
backport them, and the distribution's kernfs fixes reach the module only
through that source. Without `KERNFS_REV`, make reads the kernel release from
`KDIR` and uses the first of:

1. `SOURCE_CACHE/kernfs/<kernel release>/`, as `scripts/fetch-kernfs.sh` or
   step 4 writes it (below). Where dpkg owns `KDIR`, only if its `SOURCE`
   file records the headers package's source version: Debian and Ubuntu can
   update a kernel's source without changing its release.
2. A full kernel source tree in `KDIR` or `KDIR/source` (self-built kernels).
3. `/usr/src/linux-<kernel release>`, with or without the flavor suffix
   (SUSE `kernel-source`).
4. A Debian or Ubuntu `linux-source-*` tarball in `/usr/src` from the same
   source package version as the headers package that owns `KDIR`. make
   extracts its kernfs into `SOURCE_CACHE/kernfs/<kernel release>/`, again
   when that version changes.

There is no fallback. Without any of these, make stops before fetching
anything. For a distribution kernel (recognized by its release, such as
`*.el9*`, `*.fc43*`, `*.amzn2023*`, `*.azl3`, SUSE's `*-150600.*` or
`*-160000.*`, or by dpkg owning `KDIR`) it prints the
`scripts/fetch-kernfs.sh` command that gets the source. For any other kernel
it lists the choices:

- a self-built kernel: set `KDIR` to its source tree, or to a build tree
  whose `source` link points to it;
- a mainline test kernel: name its upstream release explicitly, e.g.
  `KERNFS_REV=v7.0`. This is for development only: the module then lacks
  any later kernfs fixes of that kernel.

`KERNFS_REV` set to a directory or a Linux revision always takes precedence.

[scripts/fetch-kernfs.sh](../scripts/fetch-kernfs.sh) obtains the source of a
distribution kernel whose devel or headers package is installed, for steps 1,
3 and 4; the [Dockerfiles](../docker/README.md) run it for every row. Give it
the package family and the kernel release:

```sh
scripts/fetch-kernfs.sh dnf "$(uname -r)"      # RHEL, Rocky, Fedora, Amazon Linux 2023
scripts/fetch-kernfs.sh tdnf "$(uname -r)"     # Azure Linux 3.0
scripts/fetch-kernfs.sh zypper "$(uname -r)"   # SLES, openSUSE Leap
scripts/fetch-kernfs.sh apt "$(uname -r)"      # Debian, Ubuntu
```

- dnf, tdnf: it downloads the source RPM that the devel package was built
  from and writes kernfs, with a `SOURCE` file naming that source package and
  version, to `SOURCE_CACHE/kernfs/<kernel release>/` (set `SOURCE_CACHE` as
  for make), under the same `flock` as make's extraction, so that concurrent
  runs keep the first complete result. RHEL's and Azure Linux's tarballs
  already carry the distribution's patches and are extracted (`cpio`, `tar`,
  and `xz` on RHEL or `gzip` on Azure Linux). Fedora and Amazon
  Linux apply theirs in `%prep`, which it runs with `rpmbuild -bp`: install
  `rpm-build`, and `python3-rpm-macros openssl` on Fedora or
  `python3-rpm-macros python3-devel` on Amazon Linux. On dnf4, `dnf download`
  needs `dnf-plugins-core`. With dnf it checks the source RPM's signature
  before it opens it (`rpmkeys` from `rpm`, and
  [scripts/check-rpm-signature.sh](../scripts/check-rpm-signature.sh), which
  must stay beside it): the keys are the local `gpgkey=` files of the enabled
  repositories that set `gpgcheck=1`, and it refuses any package without a
  good signature of one of them.
- zypper: it installs the `kernel-source` of the release (step 3).
- apt: it installs the `linux-source-<x.y>` built from the same source version
  as the headers (step 4).

It installs packages through `sudo` when not run as root. If the kernel's
source has left the repositories, it fails with a pointer to the
distribution's archive.

kernfs fixes are the distribution's: each kernel update brings its own
kernfs, as does a new source version of the same release on Debian and
Ubuntu. In an existing checkout, synchronize for the new kernel before
rebuilding; running the helper alone does not replace the previously
synchronized kernfs:

```sh
make sync                         # running kernel
make                              # build for the running kernel
make sync KDIR=/path/to/new/build # another kernel
make KDIR=/path/to/new/build
```

If make reports that the target kernel's source is missing, run the printed
`scripts/fetch-kernfs.sh` command for that kernel, then retry `make sync`.

The [tested targets](status.md#tested-targets) record which kernfs each
distribution kernel used. `upstream/UPSTREAM_TAG` records the resctrl
revision, kernfs and baseline of the last sync, and the kernel release of
`KDIR` when it was readable (`target:`). Its kernfs lines are:

- `kernfs:` the label that the module also prints when it loads: the source
  directory's name (usually the kernel release), or the Linux revision.
- `kernfs-source:` where that kernfs came from, as `<package> <version>`:
  the `SOURCE` file that `scripts/fetch-kernfs.sh` or make's `linux-source`
  extraction writes, else the one package that owns the directory's
  `fs/kernfs/*.c` files (SUSE `kernel-source`). It is `git <commit>` for a Linux
  revision, and `unknown` for a directory with neither (a self-built
  kernel's tree, or one set up by hand).

`make dist` and the packages copy both into `PROVENANCE`; the
[Docker builds](../docker/README.md) record them as `KERNFS` and
`KERNFS_SOURCE` in `buildinfo-<row>.env`.

## Source cache

With `LINUX` empty, make fetches each revision it needs with
`git fetch --depth=1 --filter=blob:none` into a bare repository for that
`LINUX_URL` under `SOURCE_CACHE/linux/`, then only the files in
`scripts/manifest.txt`. A tag fetched from one URL is never reused for
another. From GitHub this is a few MB per revision. git.kernel.org does not
support partial clone and sends a full snapshot, about 280 MB, per revision;
use it with
`LINUX_URL=https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git`.
Only tags and full commit hashes can be fetched; for abbreviated hashes or
branches, use `LINUX`. git's usual proxy settings (`https_proxy`,
`http.proxy`) apply.

`make clean` keeps the cache; remove it with `rm -rf .cache`.

Source selection restricts `SOURCE_CACHE` itself to 0700, including when it
already exists and on cache hits. Publishing the generated `upstream/` tree
also makes it owner-only (0700), whatever the process umask, so another
account cannot read the generated sources even in a shared checkout; use a
private checkout on shared build hosts.

### Offline builds

To build without network access, either:

- set `LINUX` to a local Linux checkout that has `LINUX_REV` (`git fetch
  --tags` first), with the kernel's source already in place (see
  [Source selection](#source-selection)). A `KERNFS_REV` revision must be in
  that checkout too; or
- build from a [source tarball](packages.md#source-tarball-make-dist) made by
  `make dist` with network access, using `make AUTO_SYNC=0`. It builds only
  for the kernel release it was synchronized for.

## Synchronization

`make` synchronizes the sources before building when:

- no valid source state exists: the first build, or after a failed or
  interrupted sync.
- sync inputs (the sync scripts, `scripts/manifest.txt`, `patches/`,
  `Makefile` or `Kbuild`) changed since the last sync, e.g. after `git pull`.
  make then reuses the last selection. A selection that records no
  `kernfs-source:` and took kernfs from a Linux revision is not reused: it
  may be the upstream fallback of older versions, so make stops and asks for
  `make sync` (or `make sync KERNFS_REV=<that revision>` to keep it).
- a source variable (`LINUX`, `LINUX_URL`, `LINUX_REV`, `KERNFS_REV`)
  set on the make command line selects different sources than the last sync. Source variables you do not set take their defaults.
  A kernfs directory differs when its path, its kernfs files or its `SOURCE`
  record do.

Otherwise make builds the last synchronized sources without a checkout or
network access. Source variables from the environment are only defaults and
do not cause a sync. Changing `KDIR` does not either: make warns if the last
kernfs selection does not fit `KDIR`'s kernel (a `KERNFS_REV` release of
another version, or distribution kernfs selected for another kernel); run
`make sync` for the new kernel. `make sync` always synchronizes, with the
same selection rules, and does not build. With `AUTO_SYNC=0`, make never
synchronizes: it builds only from a valid earlier sync and rejects source
variables.

Synchronization stages copied files, compatibility headers, transformations,
and patches before publishing them. A failed attempt, including a revision
that cannot be resolved or fetched, preserves the previous files but blocks
builds until a sync succeeds. Both normal make and direct
Kbuild check the recorded input/output hashes; missing state, changed sync
scripts/queues, or changed generated files are rejected. Normal make holds a
shared source lock throughout the build. Do not run a bare direct Kbuild
invocation concurrently with sync: its check is parse-time only. Source
integrity is not target-kernel compatibility or release attestation.

## Temporary patches

Source synchronization also applies the
[pending patch queue](../patches/pending/README.md), including Tony Luck's
reviewed DMR patch. This queue is separate from the permanent integration
patches. A complete reverse dry-run detects a change already present in the
baseline; partial matches or conflicts fail the sync. The applied/already-present
decisions and patch hashes are recorded in `upstream/PENDING_PATCHES`. The
selected commit and baseline are recorded in `upstream/UPSTREAM_TAG`. This
selects copied resctrl source only; no host PMT/VSEC/TPMI driver is built or
replaced.

`LINUX_REV` defaults to `v7.3`, and `tests/os-matrix/build.sh` reads the
same default. The [runtime results](status.md#tested-targets) used
`0d8395707651` (v7.2-rc6) and don't cover `v7.3`. Remove the
temporary DMR patch once the default Linux source includes it. `make test`
includes the source/patch integration tests (`tests/unit/test_source_sync.py`),
and `python3 tests/check-pmt-fallback.py` checks the local fallback mappings.
Neither tests upstream counter algorithms.

## Linux 5.11 compatibility

Use target-matched kernfs: for an unmodified 5.11 tree, its source tree in
`KDIR` or `KERNFS_REV=v5.11`.
The module selects GNU11 for the copied resctrl, probes the target callback
and static-key signatures, and backfills missing headers and helpers. The
Linux 6.5 cleanup header supplies RCU and mutex guards when absent, keeping
the copied resctrl's scope and early-return cleanup unchanged.
Private kernfs activation, removal and locking are not backported, and the
resctrl visibility calls are not patched. When the selected private kernfs
provides `kernfs_show()`, Linux's implementation is used unchanged. Otherwise
a [compatibility stub](../compat/include/resctrl_compat/kernfs.h) satisfies the
compiled dependency. It implements no visibility behavior and warns if called.
The supported Intel CPUs do not create the AMD BMEC files used by the two
callers; initialization rejects BMEC-capable CPUs before filesystem changes
when the API is absent. A [read-only source check](../scripts/check-kernfs-compat.py)
runs at the end of sync and rejects additional uses or changes to the two
guarded BMEC call blocks on old kernfs. This is a source-review boundary,
not a test of Linux's feature detection or kernfs algorithms.

If `tick_nohz_full_mask` is not exported, worker selection uses Linux's
exported tick-housekeeping mask. Domain restrictions, CPU exclusion and
the fallback when no housekeeping CPU is available remain intact. This is
conservative: a boot CPU removed from nohz_full during tick setup can still
be excluded by the configured housekeeping mask. Kernels exporting the
nohz mask keep the existing path. No host drivers or kernel configuration
are replaced.

5.11 validation is build-only; it does not establish load, filesystem,
CPU-isolation or hardware qualification. 4.19 support is out of scope.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `docker build` fails with `failed to fetch anonymous token … proxyconnect tcp: … i/o timeout` | The Docker daemon's proxy. See [Proxies](../docker/README.md#proxies). |
| `Curl error (28)`, `Could not resolve host` or a timeout in a `RUN dnf`, `apt-get` or `zypper` step | The build has no proxy. Pass `--build-arg https_proxy` etc.; see [Proxies](../docker/README.md#proxies). |
| `docker build` stops with `no kernel package <release>` | The Dockerfile's distribution doesn't have that kernel: it is another distribution's or vendor's, or it was superseded and dropped from the repositories. Use the matching Dockerfile, update the kernel, or build with make ([Kernels of other distributions and vendors](#kernels-of-other-distributions-and-vendors)). |
| `modpost` or `objtool` fails with ``/lib64/libc.so.6: version `GLIBC_2.38' not found`` | The kernel's devel package was built on a newer distribution than the build host. Build in a container of the kernel's distribution ([Kernels of other distributions and vendors](#kernels-of-other-distributions-and-vendors)). |
| make stops with `No kernfs source for kernel <release>` | Do as it prints: get the kernel's source with `scripts/fetch-kernfs.sh`, or set `KERNFS_REV` to a directory with that kernel's kernfs ([Source selection](#source-selection)). |
| The first field of `modinfo -F vermagic resctrl_compat.ko` differs from `uname -r` on the target | The module was built for another kernel. Do not load it; run `make sync KDIR=/path/to/target/build`, supplying the target kernel's kernfs source as described in [Source selection](#source-selection), then `make KDIR=/path/to/target/build`. |
