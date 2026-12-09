# SPDX-License-Identifier: GPL-2.0
# Direct external-module builds must not bypass source integrity checks.
# Kernel clean must work without a valid sync, but goal names alone can be
# spoofed in Makefile.build. Require the clean dispatcher and no building goals.
RESCTRL_BUILD_ROOT ?= $(src)
ifeq ($(and $(filter scripts/Makefile.clean %/scripts/Makefile.clean,$(MAKEFILE_LIST)),\
	$(if $(filter-out __clean,$(MAKECMDGOALS)),,y)),)
# Standalone probe fixtures (not kernel builds or mixed goals) also skip.
ifneq ($(MAKECMDGOALS):$(KERNELRELEASE):$(KBUILD_EXTMOD),probe::)
ifneq ($(shell $(or $(RESCTRL_BUILD_PYTHON),python3) "$(RESCTRL_BUILD_ROOT)/scripts/check-source-state.py" check "$(RESCTRL_BUILD_ROOT)" && echo valid),valid)
$(error Source state is not buildable; run make, or make sync, first)
endif
endif
endif

# Names that must differ from the kernel's own resctrl derive from the module
# name: the log prefix, debugfs directory and slab caches from KBUILD_MODNAME,
# and the trace system. make passes it; direct Kbuild use takes its default.
ifndef RESCTRL_MODNAME
RESCTRL_MODNAME := $(shell sed -n 's/^RESCTRL_MODNAME ?= //p' "$(RESCTRL_BUILD_ROOT)/Makefile")
endif
# An identifier: TRACE_SYSTEM is one, and lsmod would show a - as _.
ifeq ($(shell printf '%s' '$(RESCTRL_MODNAME)' | grep -Ex '[A-Za-z_][A-Za-z0-9_]*'),)
$(error RESCTRL_MODNAME must be a C identifier, not '$(RESCTRL_MODNAME)')
endif

obj-m := $(RESCTRL_MODNAME).o

# The copied resctrl uses C11 declarations even on GNU89-era target kernels.
ccflags-y += -std=gnu11
# KBUILD_MODNAME is a string literal; rename.py's TRACE_SYSTEM needs the name.
ccflags-y += -DRESCTRL_COMPAT_TRACE_SYSTEM=$(RESCTRL_MODNAME)

$(RESCTRL_MODNAME)-y := \
	upstream/fs/resctrl/rdtgroup.o \
	upstream/fs/resctrl/ctrlmondata.o \
	upstream/fs/resctrl/monitor.o \
	upstream/arch/x86/resctrl/core.o \
	upstream/arch/x86/resctrl/rdtgroup.o \
	upstream/arch/x86/resctrl/monitor.o \
	upstream/arch/x86/resctrl/ctrlmondata.o \
	upstream/arch/x86/resctrl/intel_aet.o \
	upstream/fs/kernfs/dir.o \
	upstream/fs/kernfs/file.o \
	upstream/fs/kernfs/inode.o \
	upstream/fs/kernfs/mount.o \
	upstream/fs/kernfs/symlink.o \
	compat/cacheinfo.o \
	compat/sched.o \
	compat/module.o

CFLAGS_compat/module.o := \
	-DRESCTRL_BUILD_UPSTREAM='"$(shell sed -n 1p "$(RESCTRL_BUILD_ROOT)/upstream/UPSTREAM_TAG")"' \
	-DRESCTRL_BUILD_KERNFS='"$(shell sed -n 's/^kernfs: //p' "$(RESCTRL_BUILD_ROOT)/upstream/UPSTREAM_TAG")"'

ifeq ($(RESCTRL_BUILD_STUBS),1)
$(RESCTRL_MODNAME)-y += compat/stubs.o
ccflags-y += -DRESCTRL_COMPAT_STUBS
endif

ifeq ($(RESCTRL_BUILD_FORCE_TASK_MAP),1)
ccflags-y += -DRESCTRL_COMPAT_FORCE_TASK_MAP
endif

# Probe, not version: distros backport the feature-group API (RHEL 10 6.12).
ifneq ($(RESCTRL_BUILD_FORCE_PMT_DVSEC),1)
resctrl_build_pmt_api := $(shell grep -w intel_pmt_get_regions_by_feature "$(objtree)/Module.symvers" 2>/dev/null)
endif
ifneq ($(resctrl_build_pmt_api),)
ccflags-y += -DRESCTRL_COMPAT_HAVE_PMT_FEATURE_API
else
$(RESCTRL_MODNAME)-y += compat/pmt_dvsec.o
# The back-fill must win over an older <linux/intel_vsec.h> (v6.12 to v6.16).
resctrl_build_vsec := -include $(RESCTRL_BUILD_ROOT)/compat/include/linux/intel_vsec.h
CFLAGS_upstream/arch/x86/resctrl/intel_aet.o += $(resctrl_build_vsec)
CFLAGS_compat/pmt_dvsec.o += $(resctrl_build_vsec)
endif

# $(call resctrl_build_probe,<header under srctree>,<identifier>,<RESCTRL_COMPAT_HAVE_ suffix>)
resctrl_build_probe = $(if $(shell grep -qsw '$(2)' "$(srctree)/$(1)" && echo y),-DRESCTRL_COMPAT_HAVE_$(3))
ccflags-y += $(call resctrl_build_probe,include/linux/cacheinfo.h,get_cpu_cacheinfo_level,GET_CPU_CACHEINFO_LEVEL)
ccflags-y += $(call resctrl_build_probe,arch/x86/include/asm/msr.h,rdmsrq,RDMSRQ)
ccflags-y += $(call resctrl_build_probe,include/linux/cpumask.h,cpumask_any_andnot_but,CPUMASK_ANY_ANDNOT_BUT)
ccflags-y += $(call resctrl_build_probe,arch/x86/include/asm/cpufeatures.h,X86_FEATURE_ABMC,X86_FEATURE_ABMC)
ccflags-y += $(call resctrl_build_probe,arch/x86/include/asm/cpufeatures.h,X86_FEATURE_SDCIAE,X86_FEATURE_SDCIAE)
ccflags-y += $(call resctrl_build_probe,arch/x86/include/asm/cpufeatures.h,X86_FEATURE_SMBA,X86_FEATURE_SMBA)
ccflags-y += $(call resctrl_build_probe,arch/x86/include/asm/cpufeatures.h,X86_FEATURE_BMEC,X86_FEATURE_BMEC)
ccflags-y += $(call resctrl_build_probe,arch/x86/include/asm/processor.h,x86_vfm,X86_VFM)
ccflags-y += $(call resctrl_build_probe,arch/x86/include/asm/processor.h,cpuinfo_topology,CPUINFO_TOPOLOGY)
ccflags-y += $(call resctrl_build_probe,include/linux/slab.h,kzalloc_obj,KZALLOC_OBJ)
ccflags-y += $(call resctrl_build_probe,arch/x86/include/asm/topology.h,topology_num_nodes_per_package,TOPOLOGY_NUM_NODES_PER_PACKAGE)
ccflags-y += $(call resctrl_build_probe,include/trace/events/sched.h,group_dead,SCHED_EXIT_GROUP_DEAD)
ccflags-y += $(call resctrl_build_probe,include/trace/events/sched.h,TP_ARGS.*prev_state,SCHED_SWITCH_PREV_STATE)
# v6.18 widened clone_flags from unsigned long to u64.
ccflags-y += $(call resctrl_build_probe,include/trace/events/task.h,u64 clone_flags,TASK_NEWTASK_U64)
# v5.14 renamed task_struct::state to __state.
ccflags-y += $(call resctrl_build_probe,include/linux/sched.h,__state,TASK_UNDERSCORE_STATE)
ccflags-y += $(call resctrl_build_probe,include/linux/jump_label.h,bool static_key_slow_inc_cpuslocked,STATIC_KEY_INC_RETURNS_BOOL)
# The kernfs xattr helpers' interface; compat/stubs.c defines them with it.
ccflags-y += $(call resctrl_build_probe,include/linux/xattr.h,struct simple_xattr \*simple_xattr_set,SIMPLE_XATTR_SET_RETURNS_XATTR)
ccflags-y += $(call resctrl_build_probe,include/linux/xattr.h,simple_xattr_cache_cleanup,SIMPLE_XATTR_CACHE)
ccflags-y += $(call resctrl_build_probe,include/linux/sched/isolation.h,HK_TYPE_TICK,HK_TYPE_TICK)
ccflags-y += $(call resctrl_build_probe,include/linux/rcupdate.h,DEFINE_LOCK_GUARD_0.rcu,RCU_GUARD)
ccflags-y += $(call resctrl_build_probe,include/linux/mutex.h,DEFINE_GUARD.mutex,MUTEX_GUARD)
# v7.0 rebound the mutex guard to a lock guard with context-analysis attributes.
ccflags-y += $(call resctrl_build_probe,include/linux/mutex.h,DEFINE_LOCK_GUARD_1.mutex,MUTEX_GUARD)

# The private kernfs header, unlike host headers, follows KERNFS_REV.
ifneq ($(shell grep -qsw resctrl_compat_kernfs_show "$(RESCTRL_BUILD_ROOT)/upstream/include/resctrl_compat/linux/resctrl_compat_kernfs.h" && echo y),)
ccflags-y += -DRESCTRL_COMPAT_HAVE_KERNFS_SHOW
endif
ifneq ($(shell grep -qsw resctrl_compat_kernfs_root_to_node "$(RESCTRL_BUILD_ROOT)/upstream/include/resctrl_compat/linux/resctrl_compat_kernfs.h" && echo y),)
ccflags-y += -DRESCTRL_COMPAT_HAVE_KERNFS_ROOT_TO_NODE
endif
CFLAGS_upstream/fs/resctrl/rdtgroup.o += -include $(RESCTRL_BUILD_ROOT)/compat/include/resctrl_compat/kernfs.h
ifneq ($(shell grep -qsw resctrl_compat_kernfs_locks "$(RESCTRL_BUILD_ROOT)/upstream/fs/kernfs/kernfs-internal.h" && echo y),)
ccflags-y += -DRESCTRL_COMPAT_HAVE_KERNFS_LOCKS
endif

# $(call resctrl_build_unexported,<symbol>,<RESCTRL_COMPAT_NEED_ suffix>)
resctrl_build_unexported = $(if $(shell grep -qsw '$(1)' "$(objtree)/Module.symvers" && echo y),,-DRESCTRL_COMPAT_NEED_$(2))
ccflags-y += $(call resctrl_build_unexported,seq_buf_puts,SEQ_BUF_PUTS)
ccflags-y += $(call resctrl_build_unexported,tick_nohz_full_mask,NOHZ_FULL_MASK)
ccflags-y += $(call resctrl_build_unexported,lockdep_assert_cpus_held,LOCKDEP_ASSERT_CPUS_HELD)

ccflags-y += -I$(RESCTRL_BUILD_ROOT)/upstream/include \
	-include $(RESCTRL_BUILD_ROOT)/compat/prelude.h \
	-idirafter $(RESCTRL_BUILD_ROOT)/compat/include

# define_trace.h re-includes monitor_trace.h via TRACE_INCLUDE_PATH ".".
CFLAGS_upstream/fs/resctrl/monitor.o := -I$(RESCTRL_BUILD_ROOT)/upstream/fs/resctrl
