# Using the module

This page is for administrators who have a resctrl-build module for their
kernel, either from a [package](packages.md) or from a
[source build](building.md). It covers loading the module, the options it
takes, how to check it, how it differs from the kernel's own resctrl, and what
to do when something goes wrong.

The module is `resctrl_compat` unless it was built with another
`RESCTRL_MODNAME` (see [Design](design.md#naming)). Use the module's name
wherever this page says `resctrl_compat`.

> The module has been tested on the
> [tested targets](status.md#tested-targets). Load it on a machine you can
> afford to reboot.

## Requirements

- An Intel x86-64 CPU with Resource Director Technology. On other CPUs the
  module refuses to load (`No such device`). AET also needs a CPU with AET
  telemetry: Clearwater Forest, or Diamond Rapids (not yet validated, see
  [DMR AET fallback](dmr-aet.md)).
- The exact kernel the module was built for. Do not load it into another
  kernel release: the kernel can accept it when the symbols it uses match,
  but its kernfs still comes from the kernel it was built for (see
  [Security guide](security.md#the-module-and-package-for-your-distribution)).
- Root privileges, and on Secure Boot systems a signed module (see
  [Secure Boot](#secure-boot)).
- The kernel's own resctrl unmounted when the module loads.
- Not a real-time kernel: the module refuses to load on one ([Support](support.md)).
- A kernel that lacks an upstream resctrl feature you need. If the kernel's own
  resctrl already provides all required features, use it instead (see
  [Do you need resctrl-build?](support.md#do-you-need-resctrl-build)).

## Load, mount and unload

Load the module only from a root-owned path that others cannot write. A
package installs it under `/lib/modules/`, which only root can write. A source
build leaves `resctrl_compat.ko` in the checkout, where its owner can still
replace it, so copy it to a root-owned directory first and load that copy:

```sh
MODULE=/usr/local/lib/resctrl_compat/$(uname -r)/resctrl_compat.ko
sudo install -D -m 0644 resctrl_compat.ko "$MODULE"
```

```sh
sudo umount /sys/fs/resctrl                 # only if the kernel's resctrl is mounted
sudo modprobe resctrl_compat                # from a package
#    or: sudo insmod "$MODULE"              # from a source build, staged as above
sudo mount -t resctrl resctrl /sys/fs/resctrl
# ... use /sys/fs/resctrl as usual ...
sudo umount /sys/fs/resctrl
sudo modprobe -r resctrl_compat             # or: sudo rmmod resctrl_compat
```

While the module is loaded it is the `resctrl` filesystem type: the kernel's
own type is hidden until unload, so `mount -t resctrl`, `/etc/fstab` entries
and existing tools work unchanged. It creates `/sys/fs/resctrl` if the kernel
has none. The module cannot be unloaded while the filesystem is mounted,
including a lazily unmounted one that an open file still holds. After unload
the kernel's own resctrl type is back and can be mounted again.

As with the kernel's resctrl, unmounting removes every group and returns all
tasks to the default group. Unloading also resets `IA32_PQR_ASSOC` on every
CPU.

Installing a package does not load the module, and nothing loads it at boot.
To load it at boot, use your distribution's mechanism, for example a
systemd `modules-load.d` file. Nothing must mount the kernel's resctrl before
that, or the load fails. Loading at boot is not part of the tested matrix.

## Options

The module takes one parameter, `rdt`, in the syntax of the kernel's `rdt=`
boot parameter (see `rdt=` in the kernel's
[kernel-parameters.txt](https://docs.kernel.org/admin-guide/kernel-parameters.html)).
It turns individual resctrl features on or off, for example:

```sh
sudo modprobe resctrl_compat rdt=perf          # also enable AET perf events
sudo modprobe resctrl_compat 'rdt=cmt,!mba'    # CMT on, MBA off
```

Quote options that contain `!`, which interactive shells expand.

To apply it on every load, add an `options` line to `/etc/modprobe.d/`:

```sh
echo 'options resctrl_compat rdt=perf' | sudo tee /etc/modprobe.d/resctrl_compat.conf
```

`resctrl_compat.rdt=...` on the kernel command line works too, because
`modprobe` applies it; `insmod` does not. A plain `rdt=` boot parameter
configures only the kernel's built-in resctrl, not the module.

Options take effect when the module loads. To change them, unmount, unload
and load again.

### AET events

On Clearwater Forest, AET has two event groups:

| Group | Events | Enabled |
|---|---|---|
| `energy` | `core_energy` (Joules), `activity` (Farads) | by default |
| `perf` | `stalls_llc_hit`, `c1_res`, `unhalted_core_cycles`, `stalls_llc_miss`, `c6_res`, `unhalted_ref_cycles`, `uops_retired` | with `rdt=perf` |

Upstream resctrl enables an event group only if the hardware tracks as many
RMIDs for it as resctrl supports. The perf group tracks fewer, so it needs
`rdt=perf`. Forcing it on can reduce the number of monitoring groups that
you can create: the limit is the smaller of `info/L3_MON/num_rmids` and
`info/PERF_PKG_MON/num_rmids`. `rdt=!energy` turns the energy group off.

The events cover the CPU cores only (arithmetic units, TLB, L1 and L2), not
L3, memory or I/O. The kernel's
[resctrl documentation](https://docs.kernel.org/filesystems/resctrl.html)
describes each file.

## Check what loaded

On a successful load the module logs which sources it was built from and
which code paths it chose:

```console
$ sudo dmesg | grep resctrl_compat
resctrl_compat: replacing the kernel's resctrl filesystem type until unload
resctrl_compat: resctrl v7.3, kernfs 6.8.0-147-generic, filesystem type resctrl, task ids in task_struct, AET via PCI DVSEC
```

| Field | Meaning |
|---|---|
| `resctrl` | Upstream revision the module was built from |
| `kernfs` | Source of its private kernfs copy: the target kernel's own source, usually named by its release (`PROVENANCE` names the package and version) |
| `task ids in` | `task_struct` when the kernel has the task fields, `xarray` otherwise (see [Design](design.md#task-ids-and-the-context-switch-hook)) |
| `AET via` | `PMT feature-group API` when the kernel has it, `PCI DVSEC` otherwise (see [Design](design.md#aet-discovery)) |

A package also records this in its documentation directory, in `PROVENANCE`
and `BUILDINFO` (see [Packages](packages.md#what-a-package-contains)).

After mounting, the AET resource appears beside the kernel's usual ones:

```sh
cat /sys/fs/resctrl/info/PERF_PKG_MON/mon_features   # enabled AET events
cat /sys/fs/resctrl/info/PERF_PKG_MON/num_rmids
ls /sys/fs/resctrl/mon_data/                          # mon_PERF_PKG_00 per package
```

## Example: energy of a group of tasks

```sh
cd /sys/fs/resctrl
sudo mkdir mon_groups/job1
echo "$pid" | sudo tee mon_groups/job1/tasks      # moves this thread, not its whole process
cat mon_groups/job1/mon_data/mon_PERF_PKG_00/core_energy
```

Each ID written to `tasks` moves one thread; write several IDs separated by
commas to move more in one write. `core_energy` counts up. To get power, read
it twice and divide the difference by the interval. Child tasks that a moved
task creates later join the same group.

## Differences from the kernel's resctrl

The module is the upstream resctrl code, so the filesystem behaves like the
current upstream kernel's. The differences come from being a module:

| Area | Module behavior |
|---|---|
| Names | Log prefix `resctrl_compat:`, debugfs directory `/sys/kernel/debug/resctrl_compat`, trace system `resctrl_compat` and slab caches `resctrl_compat_kernfs_*`, so that they do not collide with the kernel's resctrl |
| Coexistence | Refuses to load while the kernel's resctrl is mounted. The two never run at the same time. |
| Not included | Cache pseudo-locking, and `/proc/<pid>/cpu_resctrl_groups`. Where the kernel has that file, it reports the kernel's own resctrl, not the module's groups. |
| CPUs | Intel only |
| Context switch | `IA32_PQR_ASSOC` is written from a `sched_switch` tracepoint probe rather than in `__switch_to()`. Its overhead has not been measured yet. |
| Kernels without task fields | Task IDs are kept in a map in the module (Azure Linux 3.0, Amazon Linux 2023). Some lifetime cases differ from the kernel's. |
| AET without the PMT API | The module finds telemetry through PCI itself, with fixed RMID counts. On systems with more than one package, the package of each region comes from its device's NUMA node, and is a guess when the device has no node with CPUs, or its node's CPUs span packages. |
| Sub-NUMA Clustering before kernel 7.0 | Those kernels don't keep the count of SRAT's CPU nodes, so the module counts the nodes of the present CPUs. A boot that leaves an SNC node without a present CPU (`nr_cpus=`) runs as without SNC, as those kernels' own resctrl does. Counting the nodes from SRAT is open. |
| Telemetry device removal | Not handled: unmount and unload before unbinding or removing telemetry devices |
| Extended attributes | resctrl's files keep none: setting a `trusted.*` or `security.*` attribute fails with `EOPNOTSUPP`, so tools such as `chcon` can't relabel them |

[Status](status.md#not-yet-done) lists everything not yet validated.

## Secure Boot

The modules are not signed. With Secure Boot, the kernel loads them only
after you sign them with a machine owner key (MOK) that you enrolled with
`mokutil`. The project signs nothing, and CI holds no key
([not yet done](status.md#not-yet-done)).

Install `openssl`, `mokutil` and your distribution's development package for
the target kernel so that its `scripts/sign-file` is available. For RPM, SUSE
and Debian families:

1. In a private directory outside the checkout, generate a signing key and
   DER-encoded X.509 certificate with
   `(umask 077; openssl req -new -x509 -newkey rsa:3072 -sha256 -nodes -days 3650 -subj "/CN=resctrl-build/" -keyout MOK.priv -outform DER -out MOK.der)`.
   Keep `MOK.priv` private; only `MOK.der` is enrolled.
2. Run `sudo mokutil --import MOK.der` and set a one-time enrollment password.
   Reboot and confirm **Enroll MOK** in MokManager with that password.
3. In the directory with the key and certificate, set
   `KDIR=/lib/modules/$(uname -r)/build` (or the path of the build tree that
   matches the kernel). For a package, set `MODULE=$(modinfo -n resctrl_compat)`.
   For a source build, use the staged copy from
   [Load, mount and unload](#load-mount-and-unload) and never copy the
   checkout's `.ko` over it afterwards, which discards the signature. Sign the
   uncompressed module with
   `sudo "$KDIR/scripts/sign-file" sha256 MOK.priv MOK.der "$MODULE"`.
4. Check the signed file with `modinfo -F signer "$MODULE"`, the enrollment
   with `sudo mokutil --test-key MOK.der`, and that Secure Boot is on with
   `mokutil --sb-state`.
5. Unmount `/sys/fs/resctrl` and unload the module if it is loaded
   (`sudo umount /sys/fs/resctrl`, `sudo modprobe -r resctrl_compat`). Then
   load the signed file: `sudo modprobe resctrl_compat` for a package, or
   `sudo insmod "$MODULE"` for a source build. `modprobe` succeeds without
   loading anything while the module is already loaded, so without the
   unload this step can pass without testing the new signature.

`rpm -V` and `debsums` flag a signed installed file as modified, and
reinstalling or upgrading the module package restores the unsigned file:
re-sign after each replacement. A new kernel needs a separately built,
installed and signed module.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Load fails with `Device or resource busy`, and `dmesg` says `the kernel's resctrl is mounted; unmount it first` | Unmount `/sys/fs/resctrl`, then load again. |
| Load fails with `No such device` | Not an Intel CPU, or the CPU has no RDT feature that resctrl supports. |
| `dmesg` reports `disagrees about version of symbol` | The module was built for another kernel. Build or install it for the kernel in `uname -r`. |
| Load fails with `Invalid module format` (`ENOEXEC`), and `dmesg` says `built for kernel <release> but this is kernel <release>` | The module checks that it runs on the kernel release it was built for. On RHEL and SUSE, a kernel update can link the previous kernel's module into the new kernel's `weak-updates/`; it refuses to load there. Build and install the package for the kernel in `uname -r` ([Packages](packages.md)), or run the kernel that the module was built for. |
| Load fails with `Key was rejected by service` | Secure Boot: sign the module, see [Secure Boot](#secure-boot). |
| `modprobe: FATAL: Module resctrl_compat not found` | No package is installed for the running kernel, or the module came from a source build: use `insmod` with its path. |
| `rmmod` reports that the module is in use | The filesystem is still mounted, or a lazily unmounted one is held by an open file. Unmount, and close the file. |
| `umount: /sys/fs/resctrl: target is busy` | A process has an open file or its working directory under `/sys/fs/resctrl`. `fuser -vm /sys/fs/resctrl` lists it. |
| No `info/PERF_PKG_MON` directory | No AET telemetry was found or enabled. Check `dmesg` for the `AET via` field and for `monitoring not enabled due to insufficient RMIDs`. Use `rdt=perf` for the perf events. |

When reporting a problem, include the module's load line from `dmesg` and use
the [bug report template](https://github.com/intel/resctrl-build/issues/new/choose).
