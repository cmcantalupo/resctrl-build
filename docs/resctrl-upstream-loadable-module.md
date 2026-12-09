# Upstream resctrl as a loadable module

> **Proposal, 2026-10-06.** Research kept as written and not
> updated since. Symbol counts and line numbers refer to the Linux revisions
> named below. For how resctrl-build works today, see [Design](design.md).

## Context

Tony Luck recommended changing **upstream** resctrl so it can be built as a
loadable module (`CONFIG_X86_CPU_RESCTRL=m`), as an alternative to carrying a
vendored copy out of tree (resctrl-build). This note lists
every upstream change that path needs, including exporting the kernfs API to
modules, and what it would mean for resctrl-build.

Inputs:

- A census of what a module copy of upstream resctrl needs from the kernel,
  measured by building resctrl-build's module with `STUBS=0`
  (`scripts/census-build.sh`, `scripts/census-undef.sh`) and by loading it.
- A new census of upstream itself: Linux
  `v7.3-rc6-10-g69f80fef3153`, x86_64 `defconfig` plus `X86_CPU_RESCTRL`,
  `X86_CPU_RESCTRL_INTEL_AET` (with `INTEL_PMT_TELEMETRY=y`, `INTEL_TPMI=y`),
  `RESCTRL_FS_PSEUDO_LOCK` and `PROC_CPU_RESCTRL`. The resctrl objects were
  compiled out of tree in `/tmp/resctrl-census` (the checkout was not
  modified). `nm` listed their undefined symbols, which were then checked
  against the `EXPORT_*` macros in the tree. See "Reproduce".

## Verdict

**Feasible, and small for an upstream change.** About 14k lines of resctrl
would move into `resctrl.ko` unchanged. The conversion needs:

1. **One module, not two.** `fs/resctrl` and `arch/x86/kernel/cpu/resctrl`
   call each other (35 symbols one way, 14 the other), so separate modules
   would depend on each other in a cycle. Build both into `resctrl.ko`, the
   way `virt/kvm` is built into `kvm.ko`.
2. **A small built-in part on x86** (about 150 lines, mostly moved code):
   the context-switch state, CPU detection at boot, the `rdt=` boot
   parameter, and the `/proc/<pid>/cpu_resctrl_groups` entry point. arm64
   already splits MPAM this way (`arch/arm64/kernel/mpam.c`, 62 lines,
   always built in).
3. **Exports:** 17 kernfs functions (the main gate: Greg Kroah-Hartman and
   Tejun Heo), plus 1–3 core symbols. The other non-exported symbols are
   avoided by small resctrl-local code changes or, for two perf symbols, by
   keeping pseudo-locking built-in only.
4. **Module plumbing:** `module_init`/`module_exit`, `.owner` on the
   filesystem type, autoloading, and a teardown path that until now has
   never run on x86.
5. **Kconfig:** `X86_CPU_RESCTRL` becomes `tristate`; AET no longer requires
   PMT and TPMI to be built in.

No blocker was found. The case upstream has to stand on in-tree benefits
(next section). Out-of-tree replacement of resctrl is a side effect, not an
argument maintainers will accept.

## Why upstream would want it

| Reason | Evidence |
|---|---|
| **AET in distribution kernels.** Today `X86_CPU_RESCTRL_INTEL_AET` requires `INTEL_PMT_TELEMETRY=y && INTEL_TPMI=y`, because built-in code cannot call a module. Distributions build those as modules, so AET stays off unless they change their PMT and TPMI configuration. With `resctrl=m`, AET can depend on modular PMT and TPMI. | `arch/x86/Kconfig` (commit `1fb2daa60de6`, Tony's). Intel's Clearwater Forest BKC 6.14 kernel builds both as `=m` and loads `pmt_telemetry` as a module. |
| **Footprint.** About 90 KB (78.7 KB text, 10.5 KB data) is only needed on hardware with RDT, AMD QoS or AET. Most virtual machines do not expose these, yet they carry the code in every kernel. | `size` of the census objects; pseudo-lock is 14 KB of that. |
| **The x86 teardown path gets used and tested.** `resctrl_arch_exit()` is an `__exitcall`, which built-in kernels discard at link time, so it has never run on x86. Only MPAM's error path calls `resctrl_exit()`. | `arch/x86/kernel/cpu/resctrl/core.c` |
| **Faster development.** resctrl can be reloaded with a clean state without rebooting, which helps both selftests and development. | resctrl-build smoke and conformance loops |
| **Both architectures split the same way.** arm64 already has the context-switch hook built in and the driver in `drivers/resctrl`; x86 would get the same layout. | `arch/arm64/kernel/mpam.c`, `drivers/resctrl/` |
| **Admin control.** Blacklisting the module guarantees that nothing writes `IA32_PQR_ASSOC`, e.g. where another agent owns RDT. | — |

## How the code is coupled today (measured)

### fs ↔ arch (must end up in the same module)

| Direction | Count | Symbols |
|---|---|---|
| fs → arch | 35 | 29 `resctrl_arch_*` functions, `pqr_state`, `rdt_{enable,alloc_enable,mon_enable}_key`, `rdt_{alloc,mon}_capable` |
| arch → fs | 14 | `resctrl_init`, `resctrl_exit`, `resctrl_{online,offline}_cpu`, `resctrl_{online,offline}_{ctrl,mon}_domain`, `resctrl_enable_mon_event`, `resctrl_is_mon_event_enabled`, `resctrl_find_domain`, `resctrl_get_mon_evt_cfg`, `resctrl_rmid_realloc_{limit,threshold}` |

Separate fs and arch modules would each need symbols from the other, which
`modprobe` rejects as a cycle. Breaking the cycle would need an ops table
across the fs/arch interface, an indirect call on every arch hook and a
redesign that MPAM shares. Linking both into one module needs no interface
change.

### Kernel → resctrl (must stay built in)

| Item | Who uses it | Where it is defined today |
|---|---|---|
| `resctrl_arch_sched_in()` (inline), which reads `pqr_state` and the three `rdt_*_enable_key` static keys | `__switch_to()` in `arch/x86/kernel/process_{32,64}.c` | `pqr_state` in `core.c`, keys in arch `rdtgroup.c` |
| `resctrl_cpu_detect()` | `arch/x86/kernel/cpu/{intel,amd,hygon}.c` on the boot CPU | `core.c` |
| `proc_resctrl_show()` | `fs/proc/base.c` (`cpu_resctrl_groups`, tgid and tid tables) | `fs/resctrl/rdtgroup.c` |
| `task_struct::{closid,rmid}` | inherited by `fork` through `dup_task_struct()` | `include/linux/sched.h`, `#ifdef CONFIG_X86_CPU_RESCTRL` |
| `__setup("rdt", set_rdt_options)` | boot command line | `core.c` (in a module `__setup` compiles to nothing, so `rdt=` would be silently ignored) |

### resctrl → kernel: 180 external symbols, 28 not exported

| Group | Symbols | Used by |
|---|---|---|
| kernfs (17) | `kernfs_create_root`, `kernfs_destroy_root`, `kernfs_root_to_node`, `kernfs_get_tree`, `kernfs_free_fs_context`, `kernfs_kill_sb`, `kernfs_create_dir_ns`, `__kernfs_create_file`, `kernfs_activate`, `kernfs_show`, `kernfs_remove`, `kernfs_remove_by_name_ns`, `kernfs_rename_ns`, `kernfs_setattr`, `kernfs_get_parent`, `kernfs_break_active_protection`, `kernfs_unbreak_active_protection` | `fs/resctrl/rdtgroup.c` only |
| Cache topology | `get_cpu_cacheinfo` | arch `core.c`, fs `rdtgroup.c`, `ctrlmondata.c`, `pseudo_lock.c`, via the inline `get_cpu_cacheinfo_{id,level}()` in `include/linux/cacheinfo.h` |
| Scheduler/tasks | `tasklist_lock`, `task_curr`, `find_task_by_vpid` | fs `rdtgroup.c` (task moves and lookups) |
| Library | `seq_buf_vprintf` | fs `rdt_last_cmd_printf()` |
| Static keys | `static_key_slow_inc_cpuslocked`, `static_key_slow_dec_cpuslocked` | the inline `resctrl_arch_{enable,disable}_{alloc,mon}()` |
| MSR | `msr_set_bit`, `msr_clear_bit` (exported to KVM modules only) | arch `monitor.c` (Intel SNC, AMD ABMC), `ctrlmondata.c` (AMD SDCIAE) |
| perf | `perf_event_read_local`, `x86_perf_rdpmc_index` | arch `pseudo_lock.c` only |

kernfs exports only `kernfs_get`, `kernfs_put`, `kernfs_find_and_get_ns`
(resctrl uses these), `kernfs_notify` and `kernfs_path_from_node`. None has
been added since 2016. No kernfs-based filesystem (sysfs, cgroup, resctrl)
has ever been a module, so resctrl would be the first.

The other 152 symbols are already exported, for example
`register_filesystem`, `sysfs_create_mount_point`, cpuhp, debugfs,
`intel_pmt_get_regions_by_feature` and, for pseudo-lock,
`perf_event_create_kernel_counter`. The raw `nm` output also shows
`__SCK__*`/`__SCT__*`, `__tracepoint_*` and `__x86_*_thunk`; they are
exported with `EXPORT_STATIC_CALL_TRAMP`, `EXPORT_TRACEPOINT_SYMBOL` or from
assembly.

This matches the resctrl-build census (7.2-rc6, without pseudo-lock). The only
new items are the two perf symbols, which only pseudo-lock uses.

## Target structure

```
vmlinux (X86_CPU_RESCTRL=y or m)                   resctrl.ko (X86_CPU_RESCTRL=m)
+------------------------------------------+       +--------------------------------+
| task_struct::{closid,rmid}               |       | arch/x86/kernel/cpu/resctrl/*  |
| __switch_to() -> resctrl_arch_sched_in() |       | fs/resctrl/*                   |
| arch/x86/kernel/cpu/resctrl/sched.c:     |       |   (one composite object, as    |
|   pqr_state, rdt_*_enable_key            |       |    virt/kvm is built into kvm) |
|   resctrl_arch_{en,dis}able_{alloc,mon}  | <---- | module_init: arch late init    |
|   resctrl_cpu_detect(), rdt= boot string |  uses | module_exit: arch exit         |
| proc_resctrl_show() dispatcher           |       | rdt_fs_type.owner = THIS_MODULE|
| kernfs, cacheinfo, tasklist_lock, ...    |       +--------------------------------+
+------------------------------------------+
  exports used by the module are restricted to "resctrl" where new
```

arm64 is unchanged: `ARM64_MPAM_DRIVER` is `bool`, so the fs code stays in
vmlinux there. Making MPAM modular later is the MPAM maintainers' decision.
It would reuse every fs-side change below.

## Changes required

Sizes are lines changed, approximate. "Restricted export" means
`EXPORT_SYMBOL_FOR_MODULES(sym, "resctrl")` (added as
`EXPORT_SYMBOL_GPL_FOR_MODULES` in v6.16, renamed in v6.17; GPL-only;
documented as "only intended for in-tree modules"). Precedents in `fs/`:
`anon_inode_make_secure_inode` (kvm), `vfs_lookup_open` (nfsd),
`__kernel_write` (autofs4); 55 uses tree-wide. Core files can wrap it in a
macro that exports only when resctrl is modular, like
`EXPORT_SYMBOL_FOR_KVM()` in `include/linux/kvm_types.h`.

### A. Kconfig (x86 maintainers; Tony, Reinette)

| Change | File | Notes |
|---|---|---|
| `X86_CPU_RESCTRL`: `bool` → `tristate` | `arch/x86/Kconfig` | Keep `select ARCH_HAS_CPU_RESCTRL` and `select RESCTRL_FS` (both stay `bool`: they mean the feature exists, not where its code lives). |
| `select RESCTRL_FS_PSEUDO_LOCK if X86_CPU_RESCTRL=y` | `arch/x86/Kconfig` | See G. |
| AET: replace `INTEL_PMT_TELEMETRY=y && INTEL_TPMI=y` with `depends on INTEL_PMT_TELEMETRY=y \|\| (INTEL_PMT_TELEMETRY=m && X86_CPU_RESCTRL=m)` and the same for `INTEL_TPMI` | `arch/x86/Kconfig` | The main in-tree motivation. Commit `1fb2daa60de6` does not say why TPMI must be `=y`; ask Tony. Loading `resctrl.ko` then pulls in `pmt_telemetry` through the symbol dependency, harmless on AMD. `symbol_get()` could make the link soft if that is unwanted. |
| `#ifdef CONFIG_X86_CPU_RESCTRL` → `#if IS_ENABLED(CONFIG_X86_CPU_RESCTRL)` | `include/linux/sched.h` (task fields), `arch/x86/include/asm/resctrl.h` | When `=m` only `CONFIG_X86_CPU_RESCTRL_MODULE` is defined, so the task fields and the context-switch hook would silently disappear. Use the x86 symbol, not `ARCH_HAS_CPU_RESCTRL`: arm64 keeps its IDs in `thread_info`. |

### B. Build structure (kbuild; arm64 MPAM maintainers for their Makefile)

KVM model: generic code is compiled into the architecture's object.

```make
# fs/resctrl/Makefile.resctrl (new fragment; replaces obj- lines in fs/resctrl/Makefile)
RESCTRL_FS ?= ../../../../fs/resctrl
resctrl-y += $(RESCTRL_FS)/rdtgroup.o $(RESCTRL_FS)/ctrlmondata.o $(RESCTRL_FS)/monitor.o
resctrl-$(CONFIG_RESCTRL_FS_PSEUDO_LOCK) += $(RESCTRL_FS)/pseudo_lock.o

# arch/x86/kernel/cpu/Makefile
obj-$(subst m,y,$(CONFIG_X86_CPU_RESCTRL)) += resctrl/   # descend for obj-y too

# arch/x86/kernel/cpu/resctrl/Makefile
obj-y                         += sched.o                  # built-in part (section C)
obj-$(CONFIG_X86_CPU_RESCTRL) += resctrl.o
resctrl-y := core.o rdtgroup.o monitor.o ctrlmondata.o
resctrl-$(CONFIG_X86_CPU_RESCTRL_INTEL_AET) += intel_aet.o
resctrl-$(CONFIG_RESCTRL_FS_PSEUDO_LOCK)    += pseudo_lock.o
include $(srctree)/fs/resctrl/Makefile.resctrl
```

- `obj-m += resctrl/` alone is not enough: kbuild links a directory's
  built-in objects only when the directory is listed in `obj-y`.
- The trace-header include flags (`CFLAGS_monitor.o`,
  `CFLAGS_pseudo_lock.o`) move with their objects.
- arm64: `drivers/resctrl/Makefile` includes the same fragment into the
  built-in `mpam.o`. Alternatively, `fs/Makefile` keeps descending into
  `fs/resctrl` and skips the objects when `X86_CPU_RESCTRL=m`, which leaves
  arm64 untouched. Agree the shape with the kbuild and MPAM maintainers.
- `fs/resctrl` keeps a built-in part for the procfs dispatcher (section E).

### C. Built-in x86 part (new `arch/x86/kernel/cpu/resctrl/sched.c`, ~150 lines, mostly moved)

| Moves here | From | Exported to `resctrl` |
|---|---|---|
| `DEFINE_PER_CPU(struct resctrl_pqr_state, pqr_state)` | `core.c` | yes: the inline `resctrl_arch_sched_in()` and `resctrl_arch_set_cpu_default_closid_rmid()` in the module use it |
| `rdt_enable_key`, `rdt_alloc_enable_key`, `rdt_mon_enable_key` | arch `rdtgroup.c` | yes: read by the inline hook in the module |
| `resctrl_arch_{enable,disable}_{alloc,mon}()`, moved out of line from `asm/resctrl.h` | `asm/resctrl.h` | yes. They use `static_branch_{inc,dec}_cpuslocked()`, whose `static_key_slow_*_cpuslocked` are not exported; moving them next to the keys avoids exporting jump-label internals (they only run at mount and unmount) |
| `resctrl_cpu_detect()` (unchanged) | `core.c` | no: called at boot only |
| `rdt=` stash: `__setup("rdt", …)` copies the string into a small static buffer; `resctrl_rdt_boot_options()` returns it | `core.c` (`__setup`) | yes |
| Optional: create the `/sys/fs/resctrl` mount point at boot on capable CPUs | `fs/resctrl/rdtgroup.c` (`resctrl_init`) | — so `/etc/fstab` mounts can autoload the module (section D) |

`__switch_to()` keeps calling the inline `resctrl_arch_sched_in()`, so the
context-switch path is identical: one disabled static branch while
unmounted, with or without the module loaded. resctrl-build needs a
`sched_switch` tracepoint instead; that cost disappears.

### D. Module plumbing (Tony, Reinette)

| Change | File | Notes |
|---|---|---|
| `late_initcall(resctrl_arch_late_init)` → `module_init` | `core.c` | `module.h` already maps `late_initcall` to `module_init` in modules; say it explicitly. |
| `__exitcall(resctrl_arch_exit)` → `module_exit` | `core.c` | `__exitcall` does not exist for modules. |
| `MODULE_LICENSE("GPL")`, `MODULE_DESCRIPTION` | `core.c` | |
| `rdt_fs_type.owner = THIS_MODULE` | `fs/resctrl/rdtgroup.c` | Every superblock then holds a module reference, including lazily unmounted ones kept alive by open file descriptors. The module cannot unload while kernfs could still call into it. No effect when built in. |
| `MODULE_ALIAS_FS("resctrl")` | `fs/resctrl/rdtgroup.c` | `mount -t resctrl` loads the module on demand (needs the mount point from C). |
| `MODULE_DEVICE_TABLE(x86cpu, …)` on `X86_FEATURE_RDT_A`, `X86_FEATURE_CQM_LLC`, `X86_FEATURE_ABMC` | `core.c` | udev loads it at boot on capable CPUs, so `/sys/fs/resctrl` keeps appearing at boot as it does today. Precedents: `arch/x86/events/rapl.c`, `cstate.c`, `uncore.c`. Without RDT, init already returns `-ENODEV`. |
| `rdt=`: parse the stashed boot string, plus `module_param_cb(rdt, …, 0444)` for `modprobe.d` / `resctrl.rdt=` | `core.c` | Existing `rdt=` command lines keep working. Options only take effect at load (`rdt_options[]` is `__ro_after_init`). |
| **Fix:** `__check_quirks_intel()` must not pass a string literal to `set_rdt_options()`, which `strsep()`s it | `core.c` | Writing to a string literal is undefined behaviour. Built-in kernels get away with it because `.rodata` is still writable during initcalls. A module's `.rodata` is read-only before its init runs: resctrl-build's module hit a write fault on SKYLAKE_X and rebooted the test host. Worth sending on its own now. Fix: set `rdt_options[...].force_off` directly, or parse a copy. |

### E. `/proc/<pid>/cpu_resctrl_groups` (fs/proc, Tony, Reinette)

`fs/proc/base.c` calls `proc_resctrl_show()` directly. Choices:

- **Recommended:** a built-in dispatcher of about 40 lines. The module
  registers its show function at init and unregisters it at exit. The
  dispatcher calls it with an SRCU read lock or `try_module_get()` held, and
  prints `"res:\nmon:\n"` when no module is loaded, which is what resctrl
  prints today while unmounted. The ABI is the same for `=y` and `=m`.
- Alternatively, `PROC_CPU_RESCTRL depends on X86_CPU_RESCTRL=y`: no code,
  but the file disappears in modular kernels, an ABI difference.

### F. Teardown (Tony, Reinette): code that has never run on x86

The unload path is `module_exit` → `intel_aet_exit()` →
`cpuhp_remove_state()` → `resctrl_exit()`.

| Item | Status |
|---|---|
| `cpuhp_remove_state()` runs `resctrl_arch_offline_cpu()` on every CPU: domains removed, `clear_closid_rmid()` writes `PQR_ASSOC` 0/0 and resets `pqr_state` | correct as is |
| Tasks: unmounting (`rdt_kill_sb()` → `rmdir_all_sub()`) has already moved every task to the default group (0/0); `.owner` prevents unloading while mounted | correct as is: the fields stay valid for the next load |
| Static keys are disabled at unmount | correct as is |
| Hardware masks are reset by `resctrl_arch_reset_all_ctrls()` at unmount | correct as is |
| `resctrl_exit()` keeps the `/sys/fs/resctrl` mount point on purpose, for MPAM's fatal-error path where the filesystem may still be mounted. On module unload it must be removed, or reload hits a duplicate-entry warning. If the built-in part owns the mount point (C), nothing changes here. | **change**: an unload variant, or move the mount point |
| `intel_aet_exit()` releases the PMT regions before `cpuhp_remove_state()` removes the PERF_PKG domains | safe, since nothing can read counters while unmounted, but it has never run; review |
| Free order of `resctrl_l3_mon_resource_exit()`, `free_rmid_lru_list()`, debugfs | review with kmemleak |

resctrl-build's module has run this exact sequence on every `rmmod` on the
Clearwater Forest and Skylake-X test hosts without problems. It needed
`rcu_barrier()` and cache cleanup only for its private kernfs copy. With the
kernel's kernfs that is not needed.

State that outlives the module is in hardware only: MBM counters, cache
occupancy, AET MMIO counts on reused RMIDs. The module handles it exactly
as it does at boot.

### G. Non-kernfs dependencies (one decision each)

| Symbol | Preferred | Alternative | Maintainers |
|---|---|---|---|
| `get_cpu_cacheinfo` | `EXPORT_SYMBOL_GPL`. The public inline helpers `get_cpu_cacheinfo_{id,level}()` in `include/linux/cacheinfo.h` call it, so any module using them fails today | restricted export | Greg KH, Rafael (drivers/base) |
| `tasklist_lock` | **code change, no export (to confirm):** walk under `rcu_read_lock()`. resctrl holds the lock for reading only around `for_each_process_thread()` in `rdt_move_group_tasks()`, and RCU is enough for that walk. The lock does not keep a concurrent `fork` from copying stale IDs either: `copy_process()` copies `closid`/`rmid` in `dup_task_struct()` (`kernel/fork.c:2134`) before it takes `tasklist_lock` for writing (`:2459`). Reinette's branch `resctrl/fork_fix_v0.1` closes this window in `copy_process()` (checked on CWF: 0 of 100 stress runs left a stray on kernel 7.4.0-rc1-forkfix+). The module covers it with a fork probe instead (patch 0006). See open question 4. | restricted export, or a built-in iterator that takes the lock | Reinette, Tony; Ingo, Peter if exported. **The most contested export, if it is needed at all.** |
| `task_curr` | restricted export (no behaviour change; its memory ordering is documented against `rq->curr`) | always send the IPI to `task_cpu(t)`: correct, but more IPIs on task moves | Ingo, Peter |
| `find_task_by_vpid` | **code change, no export:** `pid_task(find_vpid(pid), PIDTYPE_PID)` under the existing `rcu_read_lock()` (the same lookup, from exported parts) | export | — |
| `seq_buf_vprintf` | **code change:** `seq_buf_printf(&last_cmd_status, "%pV", &vaf)` | `EXPORT_SYMBOL_GPL` (its sibling `seq_buf_printf` is exported) | — / Andrew |
| `static_key_slow_{inc,dec}_cpuslocked` | **avoided** by section C | export | — |
| `msr_set_bit`, `msr_clear_bit` | **code change:** read-modify-write with the inline `rdmsrq`/`wrmsrq` at the 3 call sites | add `resctrl` to the module list (now `EXPORT_SYMBOL_FOR_KVM`) | x86 |
| `perf_event_read_local`, `x86_perf_rdpmc_index` | **avoided:** pseudo-lock only in built-in kernels. It applies only to Broadwell-X, Goldmont and Goldmont Plus (`resctrl_arch_get_prefetch_disable_bits()`). Document that `pseudo-locksetup` is unavailable when modular. | restricted exports (perf) | Peter, perf |

Net core exports: `get_cpu_cacheinfo`, optionally `task_curr`, and
`tasklist_lock` only if the RCU walk is rejected.

### H. kernfs exports (Greg Kroah-Hartman, Tejun Heo): the gating item

Proposal: one patch adding `EXPORT_SYMBOL_FOR_MODULES(sym, "resctrl")` to
the 17 functions, in `fs/kernfs/{dir,file,inode,mount}.c`:

| Purpose | Functions |
|---|---|
| Root lifecycle | `kernfs_create_root`, `kernfs_destroy_root`, `kernfs_root_to_node` |
| Mount | `kernfs_get_tree`, `kernfs_free_fs_context`, `kernfs_kill_sb` |
| Create/show | `kernfs_create_dir_ns`, `__kernfs_create_file`, `kernfs_activate`, `kernfs_show` |
| Remove/rename | `kernfs_remove`, `kernfs_remove_by_name_ns`, `kernfs_rename_ns` |
| Attributes/navigation | `kernfs_setattr`, `kernfs_get_parent` |
| Self-removal during write (rmdir of a group from its own file) | `kernfs_break_active_protection`, `kernfs_unbreak_active_protection` |

Arguments for the maintainers:

- **Restricted, not general.** Only `resctrl.ko` can bind, and the export
  documentation says such exports are for in-tree modules. kernfs does not
  become a general module API.
- **No new kernfs semantics.** resctrl has been a kernfs filesystem since
  v4.10 (`kernfs_get_parent` since v5.0); these are the calls it already
  makes. The inline wrappers it calls (`kernfs_create_dir`,
  `kernfs_find_and_get`, `kernfs_remove_by_name`, `kernfs_rename`) reduce to
  the list above.
- **Module lifetime is covered by the VFS.** kernfs roots are created per
  mount (`rdtgroup_setup_root()`) and destroyed in `rdt_kill_sb()`. With
  `.owner`, a superblock pins the module, and a removed node calls no ops,
  thanks to kernfs active references. No kernfs object outlives the module
  while still pointing into its code.
- **No in-tree alternative.** sysfs, configfs and debugfs cannot provide the
  resctrl ABI (an earlier configfs-based prototype hit the limits: one-page
  `tasks`, no recursive `rmdir`, write errors lost). Vendoring kernfs is what
  resctrl-build does out of tree; it is not acceptable in tree.

Ask Greg and Tejun early with a short RFC (cover letter plus the export
patch). The rest of the series is only worth writing once they agree.

### I. Documentation and selftests

- `Documentation/filesystems/resctrl.rst`: module name, autoload, the
  `resctrl.rdt=` / `rdt=` equivalence, pseudo-lock built-in only.
- `Documentation/admin-guide/kernel-parameters.txt` (`rdt=`): the same note.
- `tools/testing/selftests/resctrl`: when `/proc/filesystems` lacks
  `resctrl`, try `modprobe resctrl` before reporting "not supported".
- Optional: a load/unload selftest (mount, groups, unmount, `rmmod`,
  `modprobe`, compare layout).

## Proposed patch series

Every patch builds and bisects. Built-in behaviour does not change anywhere
in the series; only patch 12 makes `=m` selectable. Patches 1–3 are worth
sending now, on their own.

| # | Patch | Area |
|---|---|---|
| 1 | x86/resctrl: Don't `strsep()` a string literal in `__check_quirks_intel()` | bug fix |
| 2 | fs/resctrl: Use `pid_task(find_vpid())` and `%pV` instead of `find_task_by_vpid()`/`seq_buf_vprintf()` | cleanup |
| 3 | x86/resctrl: Open-code the MSR bit updates | cleanup |
| 4 | x86/resctrl: Move the context-switch state and enable helpers to an always-built-in file | C |
| 5 | x86/resctrl: Move `resctrl_cpu_detect()` and the `rdt=` stash to the built-in file | C |
| 6 | fs/resctrl: Add `.owner`; give `resctrl_exit()` an unload variant that removes the mount point | D, F |
| 7 | fs/resctrl, proc: Route `cpu_resctrl_groups` through a registered callback | E |
| 8 | kbuild: Build `fs/resctrl` into the architecture's resctrl object | B |
| 9 | kernfs: Export the filesystem API to the resctrl module | H |
| 10 | cacheinfo: Export `get_cpu_cacheinfo()` | G |
| 11 | fs/resctrl: Walk tasks under RCU instead of `tasklist_lock`; export `task_curr` to resctrl (or always send the IPI) | G |
| 12 | x86/resctrl: Allow building resctrl as a module (`tristate`, `IS_ENABLED`, module entry/exit, params, autoload, pseudo-lock and AET Kconfig) | A, D |
| 13 | Documentation, selftests | I |

Size: about 300–400 lines added or changed outside moved code; about 150
lines move between files.

## Testing

| Test | Configurations |
|---|---|
| Builds: `X86_CPU_RESCTRL=y/m/n`, with and without AET, PMT `=y/=m`; `allmodconfig`, `allyesconfig`, randconfig; arm64 `defconfig` with MPAM (must not change) | build |
| Built-in kernel gives the same results as before the series: resctrl selftests, resctrl-build `tests/conformance.sh` tree snapshot (53 entries) and behavioural suite (28 checks) | `=y` |
| The modular kernel gives the same results as the built-in one on the same machine. resctrl-build's `conformance.sh` already runs the same suites against two implementations; adapt it to compare two boots. | `=m` vs `=y` |
| Load/unload loop ×100, with and without a mount in between; kmemleak, KASAN, lockdep, PROVE_RCU | `=m` |
| `rmmod` refused while mounted; `umount -l` with an open fd, then `rmmod` refused until the fd closes | `=m` |
| CPU hotplug during load, unload and mount | `=m` |
| `rdt=` on the command line, `resctrl.rdt=`, `modprobe.d` options; the SKYLAKE_X quirk path (a Skylake-X host) | both |
| Autoload: boot (udev x86cpu table), `mount -t resctrl` with the module unloaded, fstab | `=m` |
| `/proc/<pid>/cpu_resctrl_groups` before load, mounted, after unload | both |
| AET with modular PMT on Clearwater Forest (`rdt=perf`); AMD ABMC/SDCIAE on an AMD host if available; Intel SNC | `=m` |
| Context-switch overhead unchanged (a context-switch microbenchmark) | both |

Hosts: a Clearwater Forest system (AET) and a two-socket Skylake-X system.

## Likely objections

| Objection | Answer |
|---|---|
| "resctrl is core CPU support; keep it built in." | The parts that must be core stay built in (C), exactly as on arm64. x86 already has hardware-feature modules: `kvm`, RAPL, cstate, uncore PMUs. |
| "kernfs is not a module API." | Restricted exports, one in-tree user, no new semantics (H). |
| "`tasklist_lock` must not be exported." | Agreed: walk under RCU (G); offer a built-in iterator only if the lock really is needed. |
| "Two configurations to maintain." | `=y` stays the default for testers; randconfig and 0-day cover `=m`; the fs/arch interface does not change. |
| "Userspace sees a difference." | Boot-time autoload keeps `/sys/fs/resctrl`; `rdt=`, `cpu_resctrl_groups` and `mount -t resctrl` keep working. The only loss is pseudo-lock on three old CPU families in `=m` kernels. |
| "It exists to enable out-of-tree resctrl." | The in-tree reasons (AET with modular PMT, footprint, teardown coverage, arm64 parity) stand on their own. Do not lead with resctrl-build. |

## What it would mean for resctrl-build

On a kernel with this series and `X86_CPU_RESCTRL=m`, an out-of-tree resctrl
becomes an ordinary backport module, like Intel's out-of-tree Ethernet
drivers. Build upstream resctrl against the target kernel, install it where
it takes precedence over the in-tree module (DKMS `updates/`), and reload.
For resctrl-build that is `RESCTRL_MODNAME=resctrl` and an install under
`updates/`.

| resctrl-build today | With upstream modular resctrl |
|---|---|
| Private renamed copy of kernfs (~4.4k lines), from the target's own kernel tag, `__parent` rename, LSM/xattr stubs, `rcu_barrier()` teardown | gone: uses the exported kernfs |
| `sched_switch` tracepoint hook, its own `pqr_state` and static keys | gone: `__switch_to()` and the built-in part |
| XArray task storage when the task fields are absent | gone: the fields exist whenever resctrl is `y` or `m` |
| CPUID leaf-4 cacheinfo compat code (153 lines) | gone: `get_cpu_cacheinfo` exported |
| Hiding the kernel's `resctrl` filesystem type, load- and mount-time checks | gone: `rmmod resctrl`, or `updates/` takes precedence |
| `rename.py` for `CONFIG_*`, kernfs, `TRACE_SYSTEM`, debugfs | mostly gone: the module *is* resctrl |
| Stubs for `tasklist_lock`, `task_curr`, `find_task_by_vpid`, `seq_buf_vprintf`, static keys, MSR bits | gone |
| PCI DVSEC provider of the PMT API | still needed where the kernel lacks the feature API |
| Compat for API drift | still needed, but only for resctrl's own code |

Limits:

- **Only for kernels that contain the series**, and only where the
  distribution builds `=m`. Every kernel deployed today (RHEL 9/10, Ubuntu
  24.04/26.04, SLES 15/16, Debian 13, AL2023, Azure Linux 3) still needs
  the vendored copy that resctrl-build builds. The two approaches complement
  each other.
- **The built-in part becomes a contract between kernel and module, and it
  is not stable.** If a later upstream change touches it (new per-CPU state,
  task-field semantics, a new export), a newer module cannot load on an
  older kernel without compat or a distribution backport. Keep the built-in
  part minimal; this is the same limit MPAM would have.
- `EXPORT_SYMBOL_FOR_MODULES(..., "resctrl")` matches by module name, so an
  out-of-tree module named `resctrl` links. That works, but the documented
  intent is in-tree use. Do not present it upstream as a feature.
- Secure Boot signing of an out-of-tree replacement is still needed (see
  [Status](status.md#not-yet-done)).

## Open questions for Tony and Reinette

1. Is pseudo-lock as built-in-only acceptable, or must `=m` keep it (two perf
   exports)?
2. Build shape: the KVM-style fragment, which touches arm64's Makefile, or
   an `fs/Makefile` guard, which leaves arm64 untouched?
3. Why does AET require `INTEL_TPMI=y`? Is `=m` acceptable once resctrl
   can be `=m`?
4. `tasklist_lock`: does resctrl need it for anything beyond a stable task
   walk, or can `rdt_move_group_tasks()` use `rcu_read_lock()`? A related
   question for Reinette: a child forked while its parent is being moved
   copies the old `closid`/`rmid` before `copy_process()` takes the lock, so
   it can keep a CLOSID/RMID that `rmdir` then frees for reuse. Is that a
   known, accepted window? It exists with or without this series. Reinette's
   branch `resctrl/fork_fix_v0.1` closes it in the kernel; the module carries
   its own fix (patch 0006, [Design](design.md#fork-and-group-removal)).
5. Should the built-in part own `/sys/fs/resctrl` (fstab autoload), or is
   udev autoload at boot enough?
6. Who approaches Greg and Tejun about the kernfs exports, and when: before
   or with the RFC?
7. Should `resctrl_exit()` get a separate unload variant, or should the
   mount point move to the built-in part?
8. Interest from the MPAM side (James Morse, Ben Horgan, Dave Martin) in
   eventually making MPAM modular on the same base?

## Next steps

1. Send this summary and the open questions to Tony (and Reinette).
2. Send patch 1 (literal fix) now; it is an independent bug fix.
3. Prototype the series on Linux master; build the matrix above.
4. Boot `=y` and `=m` kernels on Clearwater Forest; run resctrl-build's `tests/smoke.sh`
   and `tests/conformance.sh` suites on both and compare.
5. RFC to the kernfs maintainers with the export patch and the
   module-lifetime argument (H).

## Reproduce the census

```bash
cd linux                               # v7.3-rc6-10-g69f80fef3153
make O=/tmp/resctrl-census defconfig
./scripts/config --file /tmp/resctrl-census/.config -e MISC_FILESYSTEMS \
  -e X86_CPU_RESCTRL -e X86_PLATFORM_DEVICES -e X86_PLATFORM_DRIVERS_INTEL \
  -e INTEL_VSEC -e INTEL_PMT_CLASS -e INTEL_PMT_TELEMETRY -e INTEL_TPMI \
  -e X86_CPU_RESCTRL_INTEL_AET -e DEBUG_FS
make O=/tmp/resctrl-census olddefconfig
make -j4 O=/tmp/resctrl-census fs/resctrl/ arch/x86/kernel/cpu/resctrl/
python3 census.py "$PWD" /tmp/resctrl-census > census.tsv   # script below
awk -F'\t' '$2 == "NOT-EXPORTED"' census.tsv
```

`census.py`: the union of `nm` `U` symbols over the 10 objects, minus those
they define, each looked up in `git grep` of `EXPORT_*(sym` lines. It
reports 39 `NOT-EXPORTED`: the 28 above plus 11 false positives. Those are
exports under a different name (`EXPORT_STATIC_CALL_TRAMP(name)` →
`__SCK__`/`__SCT__`; `EXPORT_TRACEPOINT_SYMBOL(name)` → `__tracepoint_`) or
generated by macros (`__x86_indirect_thunk_*`). `msr_set_bit` and
`msr_clear_bit` show as `NOT-EXPORTED` because `EXPORT_SYMBOL_FOR_KVM` is
not matched, which is correct for resctrl.

```python
import glob, re, subprocess, sys
SRC, OBJ = sys.argv[1], sys.argv[2]
objs = glob.glob(f"{OBJ}/fs/resctrl/*.o") + glob.glob(f"{OBJ}/arch/x86/kernel/cpu/resctrl/*.o")
defined, undef = set(), {}
for o in objs:
    for line in subprocess.run(["nm", o], capture_output=True, text=True).stdout.splitlines():
        p = line.split()
        if len(p) == 2 and p[0] == "U":
            undef.setdefault(p[1], set()).add(o.replace(OBJ + "/", ""))
        elif len(p) == 3 and p[1] in "TDBRVW":
            defined.add(p[2])
grep = subprocess.run(["git", "-C", SRC, "grep", "-hE",
    r"^\s*EXPORT_(PER_CPU_)?SYMBOL(_GPL|_FOR_MODULES|_NS|_NS_GPL)?\s*\("],
    capture_output=True, text=True).stdout
exports = {}
for line in grep.splitlines():
    m = re.match(r"\s*(EXPORT_\w+)\s*\(\s*(\w+)", line)
    if m:
        exports.setdefault(m.group(2), []).append(m.group(1))
for s in sorted(set(undef) - defined):
    print(f"{s}\t{';'.join(exports.get(s, ['NOT-EXPORTED']))}\t{','.join(sorted(undef[s]))}")
```

fs/arch coupling: symbols with `T/D/B/R` in one directory's objects and `U`
in the other's (`comm -12` of the two lists).

## Related

- [Design](design.md): how resctrl-build builds upstream resctrl as a module
  today, and the compatibility code this series would remove.
- `scripts/census-build.sh` and `scripts/census-undef.sh`: the out-of-tree
  census of the kernel symbols resctrl needs.
