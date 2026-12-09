# Security guide

This page describes the security of resctrl-build: what a build trusts,
where each part of the module's code comes from, what a build produces for
your distribution, and how loading the module changes the security of the
kernel's resctrl. It is for administrators who decide whether to build and
load the module, for module builders and packagers, and for security
reviewers.

The module is the upstream Linux resctrl filesystem. This page does not
repeat resctrl's own security model, such as who may mount it or write its
files; the kernel's
[resctrl documentation](https://docs.kernel.org/filesystems/resctrl.html)
covers that. This page covers only the ways in which resctrl-build changes
it. To report a vulnerability, follow [SECURITY.md](../SECURITY.md).

> Several limits on this page are open work; they are listed with their
> issues in [Known limitations](#known-limitations). [Status](status.md) has
> the tested targets.

- [Security objectives](#security-objectives)
- [Protected assets](#protected-assets)
- [The build](#the-build)
- [Code provenance](#code-provenance)
- [The module and package for your distribution](#the-module-and-package-for-your-distribution)
- [Effects on resctrl's security](#effects-on-resctrls-security)
- [CI](#ci)
- [Attack surface](#attack-surface)
- [Threats and mitigations](#threats-and-mitigations)
- [Recommendations](#recommendations)
- [Security fixes](#security-fixes)
- [Known limitations](#known-limitations)
- [Experimental features](#experimental-features)

## Security objectives

- **Source only.** The project publishes no modules, packages or container
  images.
  There is no project signing key, package repository or image to trust or
  to compromise. Every module comes from a build that its user runs, from
  source the user chose.
- **Upstream code, changed as little as possible.** The module's resctrl is
  the upstream Linux code of one pinned revision. It is copied unchanged,
  renamed mechanically, and changed only by a short queue of patches that
  must apply with zero fuzz.
- **kernfs from the target kernel.** The module's private kernfs comes only
  from the source of the exact kernel that the module is built for, so the
  distribution's kernfs fixes reach the module. Without that source the
  build fails; it never falls back to another kernfs.
- **Recorded provenance.** Every build records where each part of the
  module's kernel code came from and what built it. The module prints its
  sources when it loads.
- **No change that the administrator did not make.** Installing a package
  runs only `depmod`. Nothing loads the module at boot, changes the boot
  configuration or replaces a host driver. Unloading the module restores the
  kernel's own resctrl. A distribution's kernel update can make an installed
  module available to the new kernel (see **Weak updates** in
  [The module and package](#the-module-and-package-for-your-distribution)),
  but the module refuses to load into a kernel release other than the one it
  was built for.
- **resctrl's interface, unchanged.** While loaded, the module keeps
  upstream resctrl's files, permissions and behavior. Where being a module
  forces a difference, this page and
  [Usage](usage.md#differences-from-the-kernels-resctrl) document it.

## Protected assets

| Asset | Why it matters |
|---|---|
| The running kernel | The module runs in ring 0. A defect in it, or code inserted into it through a build input, can crash the system, escalate privileges or disclose memory. |
| Isolation between resctrl groups | resctrl assigns cache and memory bandwidth to groups of tasks, and reports each group's cache occupancy, memory bandwidth and, with AET, energy and activity. A task in the wrong group gets that group's resources and is counted in its data. |
| Telemetry | Energy attribution, accounting and scheduling decisions rely on the counters that the module reads and attributes. |
| The build host | A build runs the repository's scripts and the distribution's package tools, through Docker or, on the host, with `sudo` for the steps of `scripts/fetch-kernfs.sh` that need root. |
| The provenance record | Users, support and reviewers rely on `PROVENANCE`, `BUILDINFO` and the load line to know what a module contains. |

## The build

### Where the build runs

There are two ways to build, with different trust on the build host:

- **Docker** ([Docker builds](../docker/README.md), recommended). The build
  runs in a container of the target distribution. The package installs and
  the install test run as root inside the container; the synchronization,
  the compile and the packaging run as an unprivileged user (UID 1000). The
  build has network access to the distribution's repositories, the
  base image's registry and GitHub. The build steps get the source tree as
  their build context, but no Docker socket, host mounts, devices or host PID
  namespace. [.dockerignore](../.dockerignore) leaves out the host's build
  state (`.cache`, `upstream`, `out`), so a host `make` cannot change what
  the container builds. Access to Docker is itself equivalent to root on the
  host: give it only to users whom you trust as root.
- **make on the host** ([Building](building.md)). make, its Python and shell
  scripts, and Kbuild run as the user who runs make, with the host's kernel
  build tree and compiler; make needs no root privileges.
  [scripts/fetch-kernfs.sh](../scripts/fetch-kernfs.sh) does need root for
  some steps, and runs them through `sudo` when not run as root: on SUSE,
  Debian and Ubuntu it installs the kernel's source package on the host, and
  on Azure Linux it downloads the source RPM with `tdnf` into a temporary
  installroot and removes that afterwards.

### Build inputs

A build compiles code from several places into one kernel module. Whoever
controls one of these inputs controls code that runs in the kernel.

| Input | Default origin | Integrity check | Recorded as |
|---|---|---|---|
| resctrl-build: `compat/`, `patches/`, build scripts, Dockerfiles, package recipes | Your clone of this repository, or a release's source archive | Your choice of commit or release | `commit:` in `PROVENANCE`; `RESCTRL_BUILD_REV` and `RESCTRL_BUILD_COMMIT` in the build record. For GitHub source-archive builds, the commit is `unknown` and the revision is empty unless supplied with `--build-arg RESCTRL_BUILD_REV=...`. Use a git clone when commit-level provenance is required. |
| Upstream resctrl and the PMT headers ([scripts/manifest.txt](../scripts/manifest.txt)) | `LINUX_REV` (`v7.3`) from `LINUX_URL` (`https://github.com/torvalds/linux.git`) | HTTPS, and git's object hashes. The default `LINUX_REV` must resolve to the Makefile's `LINUX_COMMIT`. The tag's signature is not checked. See [Upstream Linux](#upstream-linux). | The revision and its resolved commit in `resctrl:` in `PROVENANCE`; the revision in the load line and as `UPSTREAM` in the build record |
| kernfs (`fs/kernfs`, `include/linux/kernfs.h`) | The target kernel's source package, from the build's distribution repositories (see [Distribution packages](#distribution-packages)) | The package manager; see [Distribution packages](#distribution-packages) | `kernfs:` (also in the load line) and `kernfs-source:` (package and version) in `PROVENANCE`; `KERNFS` and `KERNFS_SOURCE` in the build record |
| Kernel build tree (headers, `Module.symvers`), compiler and build tools | The build's distribution repositories: on the host, as the host configures them; in Docker builds, as the base image configures them, which for the RHEL and SLES rows are Rocky Linux's and openSUSE Leap's | The package manager | `KERNEL_PKGS`, `KERNEL_CC` and `CC_VERSION` in the build record |
| Base image (Docker builds) | Docker Hub or Microsoft's registry, by tag and digest ([table](../docker/README.md#build)). The RHEL rows use Rocky Linux images, and the SLES rows openSUSE Leap images. | The pinned index digest; BuildKit pulls that content whatever the tag points to now. `BASE_IMAGE` replaces it | `IMAGE` in the build record: the tag and digest that the build used |

Some variables replace a default origin: `LINUX` (a local Linux checkout),
`LINUX_URL`, `LINUX_REV`, `KERNFS_REV` (a kernfs directory or Linux
revision), `SOURCE_CACHE` and, for Docker builds, `BASE_IMAGE`. Whoever sets
them can change the module's code; see [Variables](building.md#variables).

#### Upstream Linux

make fetches only a tag or a full commit hash, never a branch or an
abbreviated hash, with a shallow, blobless `git fetch` over HTTPS, and then
only the files in the manifest ([Source cache](building.md#source-cache)).
It records the commit that the revision resolved to. A full commit hash
fixes the content of the files. A tag fixes only a name: the build trusts
whatever commit the remote's tag names at the first fetch. A tag fetched
from one URL is never reused for another.

To check the upstream source yourself, verify the tag in a Linux checkout of
your own, for example `git verify-tag v7.3` with Linus Torvalds' key, then
build with that checkout as `LINUX`, or with `LINUX_REV` set to the tag's
commit (`git rev-parse 'v7.3^{commit}'`) in a Docker build.

#### Distribution packages

The kernel's build tree, its source and the compilers come from the
repositories that the base image, or the host, configures. resctrl-build
adds no checks of its own; it relies on the package manager's.

A Docker build trusts the repositories of its base image's distribution,
not necessarily those of the target vendor. The `rhel9` and `rhel10` rows
build in Rocky Linux images, so their kernel's devel package, its source and
the compiler come from Rocky Linux's repositories, not Red Hat's. The
`sles16` and `sles161` rows build in openSUSE Leap images, from openSUSE's
repositories, not SUSE's. The other rows use their vendor's own images and
repositories: Fedora, Amazon Linux, Azure Linux, Debian and Ubuntu.
`BASE_IMAGE` can select another image of the same distribution; the
Dockerfiles are tested with their default images
([Docker builds](../docker/README.md#build)).

| Family | How the kernel's source is fetched | Signature check |
|---|---|---|
| apt (Debian, Ubuntu) | `apt-get install linux-source-<x.y>` | Yes: the repository's signed metadata |
| zypper (SUSE) | `zypper install kernel-source` | Yes: package signatures |
| tdnf (Azure Linux) | The source RPM, downloaded into an empty installroot | Yes: tdnf checks the signature of a downloaded package |
| dnf (RHEL, Rocky, Fedora, Amazon Linux) | The source RPM, downloaded with `dnf download --source` and unpacked with `rpm2cpio`, or with `rpm -i` for `rpmbuild -bp` | Yes, by [scripts/check-rpm-signature.sh](../scripts/check-rpm-signature.sh), before the RPM is opened: `rpmkeys --checksig` must report a good signature of a key that an enabled repository with `gpgcheck=1` names in `gpgkey=` as a local file. `dnf download` itself checks only the checksum in the repository metadata |

Packages that the Dockerfiles install with `dnf install`, `tdnf install`,
`zypper install` or `apt-get install`, such as the kernel's devel package
and the compiler, get the package manager's usual signature checks.

The dnf rows' `kernel` stage downloads the kernel's packages for the install
test with `dnf download`, which does not check signatures either. The stage
runs `scripts/check-rpm-signature.sh` on them before it installs the devel
package or uses anything from them, and the build fails on a package that
has no good signature, naming the package and the keys it tried. Rocky
Linux (which stands in for RHEL), Fedora and Amazon Linux sign their kernel
packages and source RPMs with the release keys that their base images carry
in `/etc/pki/rpm-gpg` (`/usr/share/pki/rpm-gpg` on Fedora 45). The
script imports those keys into a temporary rpm database, so it needs no
root and leaves the system's keys alone. Its trust anchor is the key files
of the base image; a different `BASE_IMAGE` brings its own
([Substituted base image](#substituted-base-image)). A host `make` takes the
keys of the host's enabled repositories the same way.

### From sources to module

`make sync` copies the files that the manifest lists, renames them
mechanically ([scripts/rename.py](../scripts/rename.py)), and applies the
[integration patches](design.md#integration-patches) and the
[pending patch queue](../patches/pending/README.md) with zero fuzz. It
publishes the result to `upstream/` only when every step succeeded, and
records the hash of every input and output. Every build checks those hashes
and refuses missing state, changed sync inputs or edited generated files
([Synchronization](building.md#synchronization)).

These checks keep a build from using stale or half-synchronized sources.
They are not a signature: anyone who can write to the checkout can also
rewrite the recorded hashes. Keep the checkout and its source cache writable
only by the user who builds.

Some of the renames matter for security ([Design](design.md#renames)):

- `EXPORT_SYMBOL*()` lines are removed, so other modules cannot call into
  the private resctrl and kernfs copies.
- kernfs symbols and slab caches, the trace system and the log prefix get
  the module's name, so they cannot collide with the kernel's own.
- `SLAB_PANIC` is dropped from kernfs, so a failed allocation fails the load
  instead of panicking the kernel.
- The `CONFIG_*` options of the copied code come from
  [compat/prelude.h](../compat/prelude.h), not from the target's Kconfig.

### Reproducibility

Builds are not reproducible. Each build resolves the distribution's newest
kernel and packages unless `KVER` names a kernel, and the packages in the
base images and the distributions' repositories change. `SOURCE_DATE_EPOCH` fixes the timestamps of the source tarball
and the packages. To compare two builds, compare their build records. To
repeat a build as closely as possible, pin `KVER`. The default `LINUX_REV` and
`BASE_IMAGE` are already fixed by a commit and a digest; if you set them, use
a full commit hash and a digest (for example `rockylinux:9@sha256:<digest>`).

## Code provenance

### What the module is made of

| Code | Origin | Who fixes its security bugs |
|---|---|---|
| Upstream resctrl: `fs/resctrl`, `arch/x86/kernel/cpu/resctrl` (including the AET code, `intel_aet.c`), the resctrl headers | Linux `LINUX_REV` | resctrl-build: a new `LINUX_REV`, or a pending patch until then. This code is newer than the distribution's resctrl on purpose, so the distribution's resctrl fixes do not apply to it. |
| PMT headers (`intel_pmt_features.h`, `intel_vsec.h`) | Linux `LINUX_REV`, copied into `compat/include/`; used when target headers are absent, with the copied `intel_vsec.h` force-included on the PCI DVSEC path even when a target header exists | resctrl-build |
| kernfs: `fs/kernfs`, `include/linux/kernfs.h` | The target kernel's own source package | The distribution, in its kernel. Its fixes reach the module when you rebuild for the updated kernel ([Rebuilding](#rebuilding)). |
| Pending patches ([patches/pending/](../patches/pending/README.md)) | Upstream patches that are not yet in `LINUX_REV`, such as the Diamond Rapids AET patch | resctrl-build; each drops out when `LINUX_REV` includes it |
| resctrl-build's own kernel code: [compat/](../compat/), the [integration patches](design.md#integration-patches), the back-fill headers in `compat/include/` (some taken from Linux) | This repository | resctrl-build |

Most of the module's code is upstream code. At `v7.3`, the copied resctrl
files have about 12,000 lines and kernfs about 5,000, against about 1,400
lines in `compat/` and 300 lines of patches.

### What a build records

| Record | Where | Contents |
|---|---|---|
| `upstream/UPSTREAM_TAG` | The checkout, after `make sync` | The resctrl revision and its commit; `kernfs:`, the kernfs label; `kernfs-source:`, the package and version kernfs came from; the baseline; the target kernel release |
| `upstream/PENDING_PATCHES` | The checkout, after `make sync` | Each pending patch, whether it was applied or was already present, and its SHA-256 |
| `PROVENANCE` | The source tarball, and each package's documentation directory | The resctrl-build version and commit, `UPSTREAM_TAG` and the pending patches |
| Build record (`buildinfo-<distribution>.env`) | Docker build output, and `BUILDINFO` in each package | The base image, the kernel release and packages, the kernel's and the build's compiler, the AET discovery path, the resctrl-build revision, and the resctrl and kernfs sources |
| Load line | The kernel log, at every load | The resctrl revision, the kernfs label, the task-ID storage and the AET discovery path |

These records are written by the build. They describe a module only as far
as you trust the checkout and the host or container that built it; they are
not signed attestations.

`kernfs-source:` is `<package> <version>` when kernfs came from a
distribution's source. It is `git <commit>` when it came from a Linux
revision through `KERNFS_REV`, which is for development only, and `unknown`
for a directory that no package owns, such as a self-built kernel's tree.
CI fails a distribution build whose record does not name a source package.

### Checking a module

- The module checks itself: it loads only into the kernel release it was
  built for, and otherwise fails with `Invalid module format` and a `dmesg`
  line that names both releases (see **One kernel** below). The checks that
  follow find a mismatch before you load, and check the module's sources.

- The load line shows the resctrl revision and the kernfs label
  ([Usage](usage.md#check-what-loaded)):

  ```sh
  sudo dmesg | grep resctrl_compat
  ```

- `PROVENANCE` and `BUILDINFO` are in the package's documentation directory.
  `kernfs-source:` must name the source of the kernel that `uname -r`
  prints, for example `linux-source-6.8.0 6.8.0-147.147` for Ubuntu's
  `6.8.0-147-generic`:

  ```sh
  rpm -qd kmod-resctrl-"$(uname -r)"                       # RHEL, Fedora, Amazon Linux, Azure Linux
  rpm -qd resctrl-kmp-default | grep -F -- "/$(uname -r)/"   # SUSE
  dpkg -L resctrl-modules-"$(uname -r)" | grep -E 'PROVENANCE|BUILDINFO'   # Debian, Ubuntu
  ```

- `modinfo resctrl_compat` shows the module that `modprobe` would load for
  the running kernel: its file, and the kernel that it was built for
  (`vermagic`). The release in `vermagic` must be the one that `uname -r`
  prints. A file under `weak-updates/` was built for another kernel (see
  **Weak updates** in
  [The module and package](#the-module-and-package-for-your-distribution)),
  and the module refuses to load there (see **One kernel**). `modinfo` shows
  a signer only if you signed the module.

  ```sh
  uname -r
  modinfo -F vermagic resctrl_compat | cut -d ' ' -f 1   # must print the same release
  modinfo -n resctrl_compat                              # the file modprobe loads
  ```

  For a module from a source build, give `modinfo` its path, such as
  `./resctrl_compat.ko`.

## The module and package for your distribution

- **One kernel.** A package holds the module built for one kernel release,
  depends on that kernel and installs files only under paths that name it,
  so `modprobe` finds the module only for that kernel, except through
  **Weak updates** below. The kernel's loader does not enforce the
  release: on kernels with `CONFIG_MODVERSIONS`, as distribution kernels
  have, it ignores the release in the module's `vermagic` and checks only
  the CRC of each kernel symbol that the module uses. The module therefore
  enforces it. The build records the release of the kernel headers it
  compiles against (`UTS_RELEASE`), and the first step of the module's
  init compares it with the running kernel's release (`init_utsname()`).
  On a mismatch, the load fails with `Invalid module format` and a `dmesg`
  line naming both releases, before the module changes any filesystem, MSR or
  kernel state. There is no override. The check compares release strings
  only: two builds of one release, such as a rebuilt or patched kernel with
  the same release string, are not told apart, so build for the kernel you
  run. The Dockerfiles' `install-test` target, which CI runs before it keeps
  any package, always checks that the module's `vermagic` names the target release and that
  `modprobe` finds the module. It also checks, with `depmod`, that every
  kernel symbol that the module uses exists, but only where the kernel's
  `System.map` has the export table; Debian ships a placeholder, so there
  the check is skipped. It does not compare symbol CRCs
  ([Docker builds](../docker/README.md#targets)).
- **Unsigned.** Neither the module nor the package is signed, and the
  project has no signing key. With Secure Boot, the kernel loads the module
  only after you sign it with a machine owner key that you enrolled
  ([Usage](usage.md#secure-boot)). Signing a module states that you trust
  it: sign only modules that you built from source you trust, and keep the
  private key off shared build hosts. SUSE's zypper installs the unsigned
  package only with `--allow-unsigned-rpm`.
- **Tainted kernel.** Loading the module
  [taints](https://docs.kernel.org/admin-guide/tainted-kernels.html) the
  kernel as out of tree (`O`), and as unsigned (`E`) where the kernel checks
  module signatures without enforcing them. Distribution support may treat a
  tainted kernel differently.
- **Install scripts.** Installing and removing a package runs only
  `depmod -a <kernel release>`. Nothing loads the module, enables it at boot
  or changes the boot configuration.
- **Kernel updates.** A package is for one kernel, and stays installed after
  a kernel update. Build and install the package for the new kernel, which
  also brings in that kernel's kernfs fixes ([Rebuilding](#rebuilding)).
  A package does not change when you update resctrl-build: rebuild the
  packages of every kernel that you still boot, and remove those of kernels
  that you removed. DKMS packages that rebuild automatically are planned.
- **Weak updates (RHEL, SUSE).** On RHEL and SUSE, installing a kernel
  links compatible modules of other kernels into the new kernel's
  `weak-updates/`. RHEL's `weak-modules --add-kernel` takes them from other
  kernels' `extra/`, where `kmod-resctrl` installs, and SUSE's
  `weak-modules2 --add-kernel` from the installed `*-kmp-<flavor>`
  packages, which include `resctrl-kmp-default`. A module qualifies when
  the new kernel has every symbol that it uses, with the same CRC. Until you
  install the package for the new kernel, `modprobe resctrl_compat` finds
  the linked module built for the previous kernel, and the load fails with
  `Invalid module format`: the module refuses to load into another kernel
  release (see **One kernel**), so the new kernel never runs the previous
  kernel's kernfs. Once the new package is installed, its module takes
  precedence: depmod searches `extra/` and `updates/` before
  `weak-updates/`.
- **CI publishes no packages.** CI builds and install-tests the packages of
  every row and discards them with the job, so no CI artifact is a package
  to install ([CI and releases](ci.md#packages)).

### Rebuilding

A rebuild brings in fixes only if it selects new sources: kernfs from the
new kernel's source, and resctrl from a `LINUX_REV` that has the fixes.

- **Docker builds** do not use the checkout's last sync, which
  [.dockerignore](../.dockerignore) leaves out: each selects kernfs from the
  source of `KVER`, and resctrl from the `LINUX_REV` of the checkout's
  Makefile, unless you set it. Pass the new kernel's release as `KVER`.
  Without `KVER`, or for a new source version of the same kernel release
  (Debian, Ubuntu), add `--no-cache`: the build cache otherwise keeps the
  kernel and the kernel source that an earlier build used
  ([Build arguments](../docker/README.md#build-arguments)).
- **make on the host** keeps the sources of the last sync. After a kernel
  update, a plain `make` builds with the previous kernel's kernfs. It warns
  only when the kernel release changes, not when Debian or Ubuntu updates
  the source of the same release. After a `git pull` that changes
  `LINUX_REV`, it synchronizes the previously selected resctrl commit again.
  Run `make sync` for the target kernel first, which selects kernfs for
  `KDIR` and resctrl from the current `LINUX_REV`, then build
  ([Synchronization](building.md#synchronization)):

  ```sh
  make sync                          # for the running kernel
  make
  make sync KDIR=/path/to/new/build  # for another kernel
  make KDIR=/path/to/new/build
  ```

Then check what the build used, in `PROVENANCE` or
`upstream/UPSTREAM_TAG`: `kernfs-source:` must name the new kernel's source
package and version, and `resctrl:` (the first lines of `UPSTREAM_TAG`) the
revision with the fixes ([What a build records](#what-a-build-records)).

## Effects on resctrl's security

These stay as in upstream resctrl: the files under `/sys/fs/resctrl`, their
permissions, the parsing of writes to them, and who may mount the
filesystem. The module's one parameter, `rdt`, is set by root when the
module loads, and anyone can read it under
`/sys/module/resctrl_compat/parameters/`.

These change because resctrl runs as a module:

| Area | Effect | More |
|---|---|---|
| Filesystem type | While loaded, the module hides the kernel's `resctrl` filesystem type and registers its own, so every resctrl mount uses the module's code. It refuses to load while the kernel's resctrl is mounted. Unloading resets `IA32_PQR_ASSOC` on every CPU and restores the kernel's type. | [Design](design.md#load-and-unload) |
| Private kernfs | The module uses its own copy of kernfs, not the kernel's. Fixes to the kernel's kernfs reach the module only when you rebuild it for the updated kernel, with its kernfs selected. | [Rebuilding](#rebuilding) |
| LSM labels | `security_kernfs_init_security()` is replaced by a no-op, so resctrl's files get no LSM labels from it. The private kernfs stores no extended attributes: setting a `security.*` or `trusted.*` attribute on a resctrl file fails with `EOPNOTSUPP`, so a label can't be set with `chcon` either. SELinux has not been validated with the module. | [Design](design.md#compatibility-selection) |
| Kernel lockdown | With lockdown on, the kernel loads only signed modules. The project does not sign them: sign the module that you build with your own key, as for Secure Boot. The module's MSR accesses, its `ioremap()` of telemetry regions and its tracepoint probes run in the kernel, which lockdown does not restrict. Lockdown has not been validated with the module. | [Usage](usage.md#secure-boot) |
| KASLR | The module finds kernel symbols and the tracepoints by name, never by address, so KASLR does not affect it. | [Design](design.md#task-ids-and-the-context-switch-hook) |
| Context switch | The module writes `IA32_PQR_ASSOC` from a probe on the `sched_switch` tracepoint, which runs on every context switch. It finds the tracepoint with `for_each_kernel_tracepoint()`, because the tracepoint is not exported. | [Design](design.md#task-ids-and-the-context-switch-hook) |
| Task IDs without task fields | On kernels without `task_struct::closid` and `rmid` (Azure Linux 3.0, Amazon Linux 2023), or with `FORCE_TASK_MAP=1`, the module keeps each task's group IDs in a map keyed by the task's address. It erases a task's entry when the task is reaped, before the address can be reused, and records nothing for a task that has already exited. Recording a task that has no entry allocates memory. A `tasks` write reserves it first, and fails with `-ENOMEM` instead of reporting a move that did not happen. The new-task probe cannot sleep: when its allocation fails, it only logs a warning, and the child starts in the default group, outside its parent's allocations and monitoring. | [Design](design.md#task-ids-and-the-context-switch-hook) |
| Fork during a group move | `tasklist_lock` is not exported, so the module walks the task list under RCU and takes its own private lock. `fork` copies a task's group IDs before the child joins the task list, so a child can join after the walk with the old IDs; after a removal, those IDs belong to a group that no longer exists. The `task_newtask` probe, which `copy_process()` fires for every new task, io_uring and vhost workers included, copies the parent's IDs again under the private lock (patch 0006), so a child that joins late gets the parent's new group. The child carries the old IDs between joining the list and the probe, before it first runs. The kernel's resctrl has the same window for all task creators. A `tasks` write can move the child in that window; the write records the move (patch 0009), and the probe keeps it. | [Design](design.md#fork-and-group-removal) |
| AET through PCI DVSEC | On kernels without the PMT feature-group API, the module walks PCI config space and maps Intel telemetry regions with `ioremap()`. It checks each BAR, range and alignment first, and does not request the regions, which the kernel's PMT driver may own. It does not hold the devices: unmount and unload before you unbind or remove a telemetry device. On systems with more than one package, the package of each region comes from its device's NUMA node, and is a guess when the device has none or its node's CPUs span packages. | [Design](design.md#the-pci-dvsec-provider) |
| `/proc/<pid>/cpu_resctrl_groups` | Where the kernel has this file, it reports the kernel's own resctrl, not the module's groups. | [Usage](usage.md#differences-from-the-kernels-resctrl) |
| Names | The log prefix, debugfs directory, trace system and slab caches take the module's name, `resctrl_compat`, so that its reports are not mistaken for the kernel's resctrl. | [Design](design.md#naming) |

`FORCE_TASK_MAP=1` and `FORCE_PMT_DVSEC=1` select the fallback paths on
kernels that do not need them. They exist to test those paths.

## CI

CI builds and install-tests every distribution from the same Dockerfiles
that users build, but publishes nothing: a release is only GitHub's source
archive of its tag ([Releases](ci.md#releases)). CI is therefore not in the
path from source to your module. It
matters for the project's source: a change that reaches `main` without
review reaches every user's next build.

[CI and releases](ci.md#trust-boundary) describes the trust boundary. In
short:

- CI runs on GitHub-hosted runners, a fresh virtual machine for every job, so
  no job can affect a later one. Builds run with `--no-cache`, in a buildx
  builder that the job creates. No self-hosted runner is used, and a test
  fails on a `self-hosted` label.
- Pull requests run through `pull_request_target`, with the base branch's
  workflow and planner. The planner authorizes only open, non-draft pull
  requests from a branch of this repository, by human authors with write
  access. Forks and bots get no CI.
- The reviewed workflow's token permissions are read-only, it uses no
  repository secrets, and every action is pinned to a full commit hash.
  [tests/unit/test_ci_policy.py](../tests/unit/test_ci_policy.py) enforces
  these for the workflow on `main`.
- CodeQL (Python and the workflows) and ShellCheck run on every pull request
  and push, in a workflow that is read-only and has no privileged trigger.
  CodeQL uploads its results to Code Scanning, and only that job has a write
  permission (`security-events`) ([Static analysis](ci.md#static-analysis)).
- Anyone with write access can run code on a hosted runner by pushing an
  edited workflow to a trigger that runs the pushed ref. An edited workflow
  can request write permissions or reference available secrets, subject to
  repository and organization controls, and can omit the policy tests. A fresh
  runner isolates host state, not repository privileges.

## Attack surface

| When | Interface | Who can use it |
|---|---|---|
| Build | The resctrl-build checkout, its `.cache` and `upstream/` | Whoever can write to them |
| Build | The variables and build arguments that select sources: `LINUX`, `LINUX_URL`, `LINUX_REV`, `KERNFS_REV`, `SOURCE_CACHE`, `BASE_IMAGE`, `KVER` | Whoever runs or configures the build |
| Build | GitHub, the distribution's repositories and the image registries | Whoever controls those services or the network path to them |
| Build | Docker, and the BuildKit cache mount that keeps the fetched upstream Linux files | Whoever can run builds on the same builder; only builds without `--no-cache` read the cache mount |
| Install | The package's scripts (`depmod`) | root |
| Load | `modprobe` or `insmod`, and the `rdt` parameter | root (`CAP_SYS_MODULE`) |
| Run | `/sys/fs/resctrl`, as in upstream resctrl | root mounts it; then as its file permissions allow |
| Run | The `sched_switch`, `task_newtask`, `sched_process_exit` and `sched_process_free` probes, and the PCI telemetry mappings | The kernel: on every context switch, task creation, exit and reaping, and when AET counters are read |
| Run | The `sched_process_free` probe (XArray variant) | The kernel: on every task reap |
| Run | `IA32_PQR_ASSOC` and the allocation and monitoring MSRs | The kernel: `IA32_PQR_ASSOC` on context switches; the other MSRs when allocations are configured and when monitoring counters are read |
| Load, CPU online | CPUID, to build the cache topology | The kernel: when the module loads, and when a CPU comes online |
| Load | The PCI config-space walk of the PCI DVSEC variant (kernels without the PMT feature-group API, or `FORCE_PMT_DVSEC=1`) | The kernel: during AET discovery |
| Run | The empty `resctrl_compat` debugfs directory | Anyone with read access to debugfs |
| Run | The trace event `resctrl_compat:mon_llc_occupancy_limbo` | Anyone with read access to tracepoints |
| Run | The hardware IDs that the `debug` mount option shows | root mounts with `debug`; then as the files' permissions allow |

## Threats and mitigations

### Tampered upstream Linux source

A compromised mirror, a moved tag or an attacker on the network gives the
build other resctrl code.

- **Mitigations:** HTTPS; only a tag or a full commit hash is fetched; the
  resolved commit is recorded; a full commit hash fixes the content; the
  Makefile's `LINUX_COMMIT` is the commit the default `LINUX_REV` must
  resolve to, and `make sync` fails on another one; you can build from a
  Linux checkout whose tag you verified ([Upstream Linux](#upstream-linux)).
- **Remaining risk:** tag signatures are not checked. A `LINUX_REV` that you
  set is checked only against a `LINUX_COMMIT` that you set too.

### Tampered distribution packages

A modified kernel source, build tree or compiler changes the module.

- **Mitigations:** the package managers' checks, and on the dnf rows
  `scripts/check-rpm-signature.sh`
  ([Distribution packages](#distribution-packages)); the build record names
  the kernel packages, the compilers and the kernfs source package.
- **Remaining risk:** on the dnf rows the keys come from the base image, and
  on a host `make` from the host's repository configuration
  ([Substituted base image](#substituted-base-image)).

### Substituted base image

Another image under the same tag, or another image through `BASE_IMAGE`,
controls the whole build, including the repositories that the build trusts.

- **Mitigations:** the default images come from the distribution projects
  themselves: the vendor for most rows, and Rocky Linux and openSUSE for the
  RHEL and SLES rows ([Distribution packages](#distribution-packages)). The
  build pulls each default image by its pinned digest, and the build record
  names the digest that was used. `BASE_IMAGE` replaces the pin and is not
  checked.
- **Remaining risk:** a digest is only as trustworthy as the image when it
  was pinned, and a registry can remove it, which fails the build until
  the maintainers refresh it with `scripts/update-base-images.sh`. Dependabot
  proposes updates to the pinned actions; nothing updates the pinned images
  automatically, so the maintainers refresh them in their update cycle.

### A harmful change to resctrl-build

Code in `compat/`, `patches/`, the scripts, the Dockerfiles or the package
recipes runs in the kernel, on the build host or at install time.

- **Mitigations:** pull requests and CI are available, and CI also runs on
  every push to `main` and every release tag; patches apply with zero fuzz;
  you build from a commit or release that you chose, and `PROVENANCE`
  records it.
- **Remaining risk:** nothing enforces review or CI. The `main` ruleset
  blocks only force pushes and deletion, so anyone with write access can
  push to `main` directly, without a pull request, a review or a passing CI
  result. [.github/CODEOWNERS](../.github/CODEOWNERS) names owners for the
  sensitive paths, but no ruleset requires their review. No ruleset restricts
  who creates `v*` release tags.

### Outdated or mismatched kernfs

A module whose kernfs lacks fixes that the running kernel has, or whose
kernfs was written for another kernel.

- **Mitigations:** kernfs comes only from the target kernel's own source,
  and make stops without it. Each Docker build selects it for `KVER`, and
  `make sync` for `KDIR`; on Debian and Ubuntu, `make sync` also extracts it
  again when the same kernel release gets a new source version. CI fails a
  build whose record does not name a kernfs source package. `modprobe`
  finds a package's module only for its own kernel, except through the
  `weak-updates/` links of RHEL and SUSE, and the module refuses to load
  into a kernel release other than the one it was built for.
- **Remaining risk:** a module's kernfs is as old as its build, and only a
  rebuild that selects the new kernel's source updates it
  ([Rebuilding](#rebuilding)). After a kernel update, a plain host `make`
  keeps the previous kernfs. It warns only when the kernel release changes,
  not when Debian or Ubuntu updates the source of the same release; run
  `make sync` after either. The load-time release check compares release
  strings only
  ([The module and package](#the-module-and-package-for-your-distribution)).
  `KERNFS_REV=<tag>`, for development, bypasses the kernfs rules above, not
  the release check.

### Vulnerabilities in the copied resctrl and PMT code

A vulnerability fixed upstream after `LINUX_REV` stays in the module.

- **Mitigations:** resctrl-build owns these fixes: a new `LINUX_REV`, or a
  pending patch until then. A Docker build of a resctrl-build revision or
  release with the fix brings it in. A host checkout needs `make sync`
  first: a plain `make` after `git pull` synchronizes the previously
  selected resctrl commit again ([Rebuilding](#rebuilding)).
- **Detection:** the maintainers run `scripts/check-upstream-fixes.py` at
  least weekly and before every release. It compares the Linux kernel
  CNA's records with `LINUX_REV` and lists later fix commits
  ([Update cycle](releasing.md#update-cycle)).
- **Remaining risk:** a fix is available to you only after you rebuild from a
  revision that has it. The deadlines are in
  [Response time](releasing.md#response-time); the CHANGELOG names the CVEs.
  The check is a maintainer step, not a scheduled job.

### Defects in resctrl-build's kernel code

A memory-safety, locking or lifetime bug in the context-switch hook, the
task map, the PCI DVSEC walk or the filesystem registration.

- **Mitigations:** unit tests compile the PCI DVSEC provider and the task
  map against mocked kernel APIs. They check that every PCI DVSEC path
  releases what it acquired, the task map's lifetime and allocation cases,
  and the order in which the context-switch hook is registered and torn
  down. CI
  compiles the module for every distribution, on the native and the
  fallback paths, with `W=1` in its OS builds. The live tests compare the
  module with the kernel's resctrl on hardware ([Testing](testing.md)).
- **Remaining risk:** leak and fault-injection results cover one debug
  kernel only ([Known limitations](#known-limitations)), and the known
  lifetime gaps.

### Compromise of the build host

A harmful input runs code on the build host.

- **Mitigations:** Docker builds run in a container without host mounts or
  the Docker socket. A build needs no credentials, and Docker leaves the
  proxy build arguments out of the image history
  ([Docker builds](../docker/README.md#notes)).
- **Remaining risk:** Docker access, and BuildKit's privileged container
  where a `docker-container` builder is used, are equivalent to root on the
  host. A host make runs the repository's code as your user, and
  `scripts/fetch-kernfs.sh` runs package tools with `sudo`. Build on a host
  or virtual machine that is dedicated to builds.

### Tampered source cache

Someone who can write to the checkout, its `.cache` or the builder's cache
mount changes the sources between the fetch and the build.

- **Mitigations:** the recorded hashes reject stale or edited generated
  files; a tag fetched from one URL is never reused for another. A
  `--no-cache` build starts with the builder's source cache mount empty and
  fetches upstream Linux again, so it does not read what earlier builds left
  there. CI uses its own builder and `--no-cache`.
- **Remaining risk:** the hashes are not a signature. Keep the checkout and
  cache private, and on a builder that others use, build with
  `--no-cache`.

## Recommendations

1. Build from a release, or a commit that you reviewed, with the Dockerfile
   of your distribution, on a host or virtual machine that is dedicated to
   builds. Until review rules exist for `main` and for release tags, a
   commit on `main` or a release tag is not necessarily reviewed: review
   what you build.
2. Pin what you can: `KVER`. Keep the pinned defaults of `LINUX_REV` and
   `BASE_IMAGE`; if you set them, use a full commit hash and a digest. Use a builder that only you use, or
   `--no-cache`, which also starts the build's source cache mount empty
   ([Tampered source cache](#tampered-source-cache)).
3. Before installing a package, check its `PROVENANCE` and `BUILDINFO`: the
   resctrl-build commit, the resctrl revision, and a `kernfs-source:` that
   names your kernel's source package. A build from a release's source
   archive records only the release version, not the commit
   ([Build inputs](#build-inputs)): build from a git clone when you need to
   check the commit. The module refuses to load into another kernel release;
   check that it was built for the running kernel before you load it
   ([Checking a module](#checking-a-module)), to find a mismatch early.
4. With Secure Boot, sign the module with your own machine owner key, and
   keep the private key off shared build hosts.
5. Rebuild after every kernel update, and for every kernel that you still
   boot after every resctrl-build release, as [Rebuilding](#rebuilding)
   describes: on the host, `make sync` before `make`. Then check the
   recorded sources. Remove the packages of kernels that you removed.
6. Use the default build. Leave `FORCE_TASK_MAP` and `FORCE_PMT_DVSEC` to
   testing, and `KERNFS_REV` to development.
7. Unmount resctrl and unload the module before you unbind or remove a
   telemetry device.
8. Report vulnerabilities as [SECURITY.md](../SECURITY.md) describes, not
   in public issues.

## Security fixes

| Code | Fixed by | Reaches your module when |
|---|---|---|
| resctrl and the PMT headers | resctrl-build: a new `LINUX_REV`, or a pending patch | you rebuild from a resctrl-build revision or release with the fix, with sources selected again |
| resctrl-build's own code | resctrl-build | you rebuild from a revision or release with the fix |
| kernfs | Your distribution, in its kernel | you rebuild for the updated kernel, with its kernfs selected |
| The kernel, the compiler and the other distribution packages | Your distribution | you update them, and rebuild the module for a new kernel |

A rebuild selects new sources only as [Rebuilding](#rebuilding) describes:
a Docker build with the new `KVER`, or `make sync` before `make` on the
host. Check the recorded sources afterwards, and the module before you
load it ([Checking a module](#checking-a-module)).

How quickly resctrl-build ships fixes to the copied resctrl and PMT files is
defined in [Response time](releasing.md#response-time).

## Known limitations

- Nothing enforces review or CI: writers can push to `main` directly, without a pull request, review or passing CI result; no ruleset restricts who creates `v*` release tags; [.github/CODEOWNERS](../.github/CODEOWNERS) names owners for the sensitive paths, but no ruleset requires their review
- The module and packages are not signed; the Secure Boot signing procedure in
  [Usage](usage.md#secure-boot) is documented, but not tested on a Secure Boot
  host
- CI is written for GitHub-hosted runners, which the repository can use only after its move to a public home; the first runs there verify the builds, registry limits and disk
- On kernels without the task fields, a child whose allocation fails when it is created starts in the default group
- Removing a telemetry device while AET is in use
- SELinux is not validated (no SELinux host was tested), and the context-switch
  overhead is not measured
- Leak and fault-injection results (KASAN, lockdep, kmemleak and failslab; load,
  unload, mount, the `tasks` write and 200 reload cycles) cover one debug
  kernel, 7.0.12, not the other kernels, and not `FORCE_TASK_MAP=1` mounts and
  unloads
- The runtime results cover upstream resctrl v7.2-rc6, not the default v7.3, and
  four rows (`sles161`, `fedora44`, `fedora45`, `amazonlinux2023`) are only
  build-tested ([Status](status.md#tested-targets))
- On kernels before 7.0, a boot that leaves a Sub-NUMA Clustering node without a
  present CPU (`nr_cpus=`) runs as without SNC, as those kernels' own resctrl
  does ([Usage](usage.md#differences-from-the-kernels-resctrl))
- A failed `register_filesystem()` at unload is only logged; unload completes but leaves the kernel's `resctrl` type unregistered
- Loading two builds with different `RESCTRL_MODNAME`s at the same moment can leave the kernel's built-in `resctrl` type unregistered until reboot; it needs root and has no memory-safety effect
- Unknown `rdt=` tokens are ignored, as with the kernel's boot parameter
- No automatic rebuild after a kernel update
- Builds are not reproducible

## Experimental features

Opt-in experimental features are proposed for a later version. They are
not in this tree, and this guide covers only the default build. As
proposed, each is chosen by name when the module is built, is never part of
the default build, and is outside the guarantees on this page. Some would
change the module's security properties: for example, `oob` would send each
new group's RMID and path to the BMC. Each needs its own security review
before it merges.
