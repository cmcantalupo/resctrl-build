/* SPDX-License-Identifier: GPL-2.0 */
/*
 * Backfills for APIs the vendored upstream code uses but a target lacks.
 * Guards are RESCTRL_COMPAT_HAVE_* from header probes in Kbuild, never kernel
 * version: distros backport (RHEL 10's 6.12 has cpumask_any_andnot_but from
 * v6.16).
 */
#ifndef _RESCTRL_COMPAT_KCOMPAT_H
#define _RESCTRL_COMPAT_KCOMPAT_H

/* Token-identical to msr-index.h, so a kernel that has them sees no conflict. */
#define MSR_RMID_SNC_CONFIG		0xca0
#define MSR_IA32_SMBA_BW_BASE		0xc0000280
#define MSR_IA32_L3_QOS_ABMC_CFG	0xc00003fd
#define MSR_IA32_L3_QOS_EXT_CFG		0xc00003ff
#define MSR_IA32_EVT_CFG_BASE		0xc0000400
/* Private to arch/x86/kernel/cpu/resctrl before v6.2. */
#define MSR_IA32_L3_QOS_CFG		0xc81
#define MSR_IA32_L2_QOS_CFG		0xc82
#define MSR_IA32_QM_EVTSEL		0xc8d
#define MSR_IA32_QM_CTR			0xc8e
#define MSR_IA32_PQR_ASSOC		0xc8f
#define MSR_IA32_L3_CBM_BASE		0xc90
#define MSR_IA32_L2_CBM_BASE		0xd10
#define MSR_IA32_MBA_THRTL_BASE		0xd50
#define MSR_IA32_MBA_BW_BASE		0xc0000200

#include <linux/pci_regs.h>
#ifndef PCI_DVSEC_HEADER1_VID
#define PCI_DVSEC_HEADER1_VID(x)	((x) & 0xffff)
#endif
#ifndef PCI_DVSEC_HEADER2_ID
#define PCI_DVSEC_HEADER2_ID(x)	((x) & 0xffff)
#endif

#ifndef __counted_by					/* v6.5 */
#define __counted_by(member)
#endif

#include <linux/cpumask.h>
/* Same initializer as Linux: pointer off-stack, otherwise an inline array. */
#ifndef CPUMASK_VAR_NULL
#ifdef CONFIG_CPUMASK_OFFSTACK
#define CPUMASK_VAR_NULL NULL
#else
#define CPUMASK_VAR_NULL {}
#endif
#endif

#ifndef RESCTRL_COMPAT_HAVE_GET_CPU_CACHEINFO_LEVEL		/* v6.11 */
#include <linux/cacheinfo.h>
#include <linux/cpu.h>

static inline struct cacheinfo *get_cpu_cacheinfo_level(int cpu, int level)
{
	struct cpu_cacheinfo *ci = get_cpu_cacheinfo(cpu);
	int i;

	lockdep_assert_cpus_held();

	for (i = 0; i < ci->num_leaves; i++) {
		if (ci->info_list[i].level == level) {
			if (ci->info_list[i].attributes & CACHE_ID)
				return &ci->info_list[i];
			return NULL;
		}
	}

	return NULL;
}
#endif

#ifndef RESCTRL_COMPAT_HAVE_RDMSRQ				/* v6.16 rename of rdmsrl() */
#define rdmsrq(msr, val)		rdmsrl(msr, val)
#define wrmsrq(msr, val)		wrmsrl(msr, val)
#define rdmsrq_safe(msr, p)		rdmsrl_safe(msr, p)
#define wrmsrq_safe(msr, val)		wrmsrl_safe(msr, val)
#define rdmsrq_on_cpu(cpu, msr, p)	rdmsrl_on_cpu(cpu, msr, p)
#define wrmsrq_on_cpu(cpu, msr, val)	wrmsrl_on_cpu(cpu, msr, val)
#endif

#ifndef RESCTRL_COMPAT_HAVE_CPUMASK_ANY_ANDNOT_BUT		/* v6.16 */
#include <linux/cpumask.h>

static inline unsigned int cpumask_any_andnot_but(const struct cpumask *mask1,
						  const struct cpumask *mask2,
						  int cpu)
{
	unsigned int i;

	for_each_cpu(i, mask1)
		if (i != cpu && !cpumask_test_cpu(i, mask2))
			return i;
	return nr_cpu_ids;
}
#endif

#ifndef RESCTRL_COMPAT_HAVE_RCU_GUARD
#include <linux/rcupdate.h>
#include <linux/cleanup.h>
#ifndef __cleanup
#define __cleanup(func) __attribute__((__cleanup__(func)))
#endif
/* Same binding as Linux rcupdate.h; keep the copied scopes unchanged. */
DEFINE_LOCK_GUARD_0(rcu, rcu_read_lock(), rcu_read_unlock())
#endif

#ifndef RESCTRL_COMPAT_HAVE_MUTEX_GUARD
#include <linux/mutex.h>
#include <linux/cleanup.h>
/* Same binding as Linux mutex.h, including scoped_guard() cleanup. */
DEFINE_GUARD(mutex, struct mutex *, mutex_lock(_T), mutex_unlock(_T))
#endif

#include <linux/once.h>
#ifndef DO_ONCE_SLEEPABLE
#include <linux/mutex.h>
/* Linux lib/once.c's sleepable serialization, without the jump-label fast path. */
#define DO_ONCE_SLEEPABLE(func, ...) \
	({ \
		static DEFINE_MUTEX(once_mutex); \
		static bool done; \
		bool ran = false; \
		mutex_lock(&once_mutex); \
		if (!done) { \
			func(__VA_ARGS__); \
			done = true; \
			ran = true; \
		} \
		mutex_unlock(&once_mutex); \
		ran; \
	})
#endif

/* AMD-only resctrl features; any bit never set on Intel works (Intel-only target). */
#ifndef RESCTRL_COMPAT_HAVE_X86_FEATURE_SMBA		/* v6.3 */
#define X86_FEATURE_SMBA X86_FEATURE_ZEN
#endif
#ifndef RESCTRL_COMPAT_HAVE_X86_FEATURE_BMEC		/* v6.3 */
#define X86_FEATURE_BMEC X86_FEATURE_ZEN
#endif
#ifndef RESCTRL_COMPAT_HAVE_X86_FEATURE_ABMC			/* v6.18 */
#define X86_FEATURE_ABMC X86_FEATURE_ZEN
#endif
#ifndef RESCTRL_COMPAT_HAVE_X86_FEATURE_SDCIAE		/* v6.19 */
#define X86_FEATURE_SDCIAE X86_FEATURE_ZEN
#endif

#ifndef RESCTRL_COMPAT_HAVE_KZALLOC_OBJ			/* v7.0 */
#define __resctrl_compat_default_gfp(a, b, ...) b
#define resctrl_compat_default_gfp(...) __resctrl_compat_default_gfp(, ##__VA_ARGS__, GFP_KERNEL)
#define kzalloc_obj(P, ...) \
	((typeof(P) *)kzalloc(sizeof(P), resctrl_compat_default_gfp(__VA_ARGS__)))
#define kzalloc_objs(P, COUNT, ...) \
	((typeof(P) *)kcalloc(COUNT, sizeof(P), resctrl_compat_default_gfp(__VA_ARGS__)))
#endif

#include <linux/slab.h>
#ifndef kzalloc_flex
/* The copied AET call uses the default GFP_KERNEL and sets its own count. */
#define kzalloc_flex(P, MEMBER, COUNT) \
	kzalloc(struct_size((typeof(P) *)NULL, MEMBER, COUNT), GFP_KERNEL)
#endif

#ifndef RESCTRL_COMPAT_HAVE_TOPOLOGY_NUM_NODES_PER_PACKAGE	/* v7.0 */
#include <linux/nodemask.h>
#include <linux/topology.h>
/*
 * v7.0 counts the nodes that SRAT gives CPUs. Possible nodes also include
 * memory-only (CXL) nodes, which would make SNC look enabled, and x86's
 * numa_init_array() maps CPU slots that SRAT lacks round-robin onto them.
 */
static inline unsigned int topology_num_nodes_per_package(void)
{
	nodemask_t nodes;
	int cpu;

	nodes_clear(nodes);
	for_each_present_cpu(cpu)
		if (cpu_to_node(cpu) != NUMA_NO_NODE)
			node_set(cpu_to_node(cpu), nodes);
	return DIV_ROUND_UP(nodes_weight(nodes), topology_max_packages());
}
#endif

#ifndef CONFIG_NO_HZ_FULL
#include <linux/cpumask.h>
/* Declared only with CONFIG_NO_HZ_FULL before v6.9; unused without it. */
extern cpumask_var_t tick_nohz_full_mask;
#endif

#if defined(CONFIG_NO_HZ_FULL) && defined(RESCTRL_COMPAT_NEED_NOHZ_FULL_MASK)
#include <linux/tick.h>
#include <linux/sched/isolation.h>
#ifdef RESCTRL_COMPAT_HAVE_HK_TYPE_TICK
#define RESCTRL_COMPAT_HK_TICK HK_TYPE_TICK
#else
#define RESCTRL_COMPAT_HK_TICK HK_FLAG_TICK
#endif
/*
 * Older kernels do not export the nohz mask. Use their configured tick
 * housekeeping set, also in the patched worker selector. This is conservative:
 * a boot CPU removed from nohz_full by tick setup can remain non-housekeeping.
 * Do not reconstruct or reach into the kernel's private nohz state.
 */
#define RESCTRL_COMPAT_USE_HOUSEKEEPING_MASK
#define tick_nohz_full_cpu(cpu) \
	(tick_nohz_full_enabled() && \
	 !cpumask_test_cpu((cpu), housekeeping_cpumask(RESCTRL_COMPAT_HK_TICK)))
#endif

#ifndef RESCTRL_COMPAT_HAVE_X86_VFM				/* v6.10 */
/* Model numbers stand in for VFM values: Intel family 6 only. */
#define x86_vfm				x86_model
#define X86_MATCH_VFM(vfm, data)	X86_MATCH_VENDOR_FAM_MODEL(INTEL, 6, vfm, data)
#define INTEL_HASWELL_X			0x3F
#define INTEL_BROADWELL_X		0x4F
#define INTEL_SKYLAKE_X			0x55
#define INTEL_ICELAKE_X			0x6A
#define INTEL_SAPPHIRERAPIDS_X		0x8F
#define INTEL_EMERALDRAPIDS_X		0xCF
#define INTEL_GRANITERAPIDS_X		0xAD
#define INTEL_ATOM_CRESTMONT_X		0xAF
#define INTEL_ATOM_DARKMONT_X		0xDD
#endif

#ifdef RESCTRL_COMPAT_HAVE_CPUINFO_TOPOLOGY			/* v6.7 */
#define resctrl_compat_apicid(cpu)		cpu_data(cpu).topo.apicid
#else
#define resctrl_compat_apicid(cpu)		cpu_data(cpu).apicid
#endif

#endif
