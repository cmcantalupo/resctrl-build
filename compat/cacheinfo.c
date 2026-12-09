// SPDX-License-Identifier: GPL-2.0
/*
 * get_cpu_cacheinfo() is not exported. Rebuild the fields resctrl reads
 * (level, type, size, id, shared_cpu_map) from CPUID leaf 4, following the
 * Intel path of arch/x86/kernel/cpu/cacheinfo.c.
 */
#undef pr_fmt
#define pr_fmt(fmt) KBUILD_MODNAME ": " fmt

#include <linux/bitops.h>
#include <linux/cacheinfo.h>
#include <linux/cpu.h>
#include <linux/cpuhotplug.h>
#include <linux/slab.h>
#include <asm/cpuid/api.h>
#include <asm/processor.h>

#define RESCTRL_COMPAT_MAX_CACHE_LEAVES	16

/* Indexed by CPU; num_leaves stays 0 until the CPU has been online once. */
static struct cpu_cacheinfo *resctrl_compat_cci;
static int resctrl_compat_cci_state;

static const enum cache_type resctrl_compat_cache_type[] = {
	[1] = CACHE_TYPE_DATA,
	[2] = CACHE_TYPE_INST,
	[3] = CACHE_TYPE_UNIFIED,
};

struct cpu_cacheinfo *resctrl_compat_get_cpu_cacheinfo(unsigned int cpu)
{
	return &resctrl_compat_cci[cpu];
}

static unsigned int resctrl_compat_num_cache_leaves(void)
{
	unsigned int eax, ebx, ecx, edx, i;

	for (i = 0; i < RESCTRL_COMPAT_MAX_CACHE_LEAVES; i++) {
		cpuid_count(4, i, &eax, &ebx, &ecx, &edx);
		if (!(eax & 0x1f))
			break;
	}
	return i;
}

/* CPUHP_AP_ONLINE_DYN callbacks run on @cpu with the hotplug lock held. */
static int resctrl_compat_cacheinfo_online(unsigned int cpu)
{
	struct cpu_cacheinfo *cci = &resctrl_compat_cci[cpu];
	u32 apicid = resctrl_compat_apicid(cpu);
	unsigned int eax, ebx, ecx, edx, idx, n, type, sib;
	struct cacheinfo *ci, *sib_ci;

	n = resctrl_compat_num_cache_leaves();
	if (!cci->info_list) {
		cci->info_list = kcalloc(n, sizeof(*ci), GFP_KERNEL);
		if (!cci->info_list)
			return -ENOMEM;
	} else if (WARN_ON_ONCE(n != cci->num_leaves)) {
		return -EINVAL;
	}

	for (idx = 0; idx < n; idx++) {
		ci = &cci->info_list[idx];
		cpuid_count(4, idx, &eax, &ebx, &ecx, &edx);
		type = eax & 0x1f;

		ci->level = (eax >> 5) & 0x7;
		ci->type = type < ARRAY_SIZE(resctrl_compat_cache_type) ?
			   resctrl_compat_cache_type[type] : CACHE_TYPE_NOCACHE;
		ci->coherency_line_size = (ebx & 0xfff) + 1;
		ci->physical_line_partition = ((ebx >> 12) & 0x3ff) + 1;
		ci->ways_of_associativity = ((ebx >> 22) & 0x3ff) + 1;
		ci->number_of_sets = ecx + 1;
		ci->size = ci->coherency_line_size * ci->physical_line_partition *
			   ci->ways_of_associativity * ci->number_of_sets;
		ci->id = apicid >> get_count_order(((eax >> 14) & 0xfff) + 1);
		ci->attributes = CACHE_ID;
		cci->num_levels = max(cci->num_levels, ci->level);

		cpumask_clear(&ci->shared_cpu_map);
		cpumask_set_cpu(cpu, &ci->shared_cpu_map);
		/* Same leaf index and same id, as in __cache_cpumap_setup(). */
		for_each_online_cpu(sib) {
			if (sib == cpu || idx >= resctrl_compat_cci[sib].num_leaves)
				continue;
			sib_ci = &resctrl_compat_cci[sib].info_list[idx];
			if (sib_ci->id != ci->id)
				continue;
			cpumask_set_cpu(sib, &ci->shared_cpu_map);
			cpumask_set_cpu(cpu, &sib_ci->shared_cpu_map);
		}
	}
	cci->num_leaves = n;
	cci->cpu_map_populated = true;
	return 0;
}

/* Keeps ids valid for an offline CPU, like the kernel's cacheinfo. */
static int resctrl_compat_cacheinfo_offline(unsigned int cpu)
{
	struct cpu_cacheinfo *cci = &resctrl_compat_cci[cpu];
	unsigned int idx, sib;
	struct cacheinfo *ci;

	for (idx = 0; idx < cci->num_leaves; idx++) {
		ci = &cci->info_list[idx];
		for_each_cpu(sib, &ci->shared_cpu_map)
			if (sib != cpu)
				cpumask_clear_cpu(cpu,
					&resctrl_compat_cci[sib].info_list[idx].shared_cpu_map);
		cpumask_clear(&ci->shared_cpu_map);
		cpumask_set_cpu(cpu, &ci->shared_cpu_map);
	}
	cci->cpu_map_populated = false;
	return 0;
}

static void resctrl_compat_cacheinfo_free(void)
{
	unsigned int cpu;

	for (cpu = 0; cpu < nr_cpu_ids; cpu++)
		kfree(resctrl_compat_cci[cpu].info_list);
	kfree(resctrl_compat_cci);
	resctrl_compat_cci = NULL;
}

int resctrl_compat_cacheinfo_init(void)
{
	int ret;

	resctrl_compat_cci = kcalloc(nr_cpu_ids, sizeof(*resctrl_compat_cci), GFP_KERNEL);
	if (!resctrl_compat_cci)
		return -ENOMEM;

	/*
	 * Set up before resctrl's own state, so this runs first when a CPU
	 * comes online and last when it goes offline.
	 */
	ret = cpuhp_setup_state(CPUHP_AP_ONLINE_DYN, KBUILD_MODNAME "/cacheinfo:online",
				resctrl_compat_cacheinfo_online, resctrl_compat_cacheinfo_offline);
	if (ret < 0) {
		resctrl_compat_cacheinfo_free();
		return ret;
	}
	resctrl_compat_cci_state = ret;
	return 0;
}

void resctrl_compat_cacheinfo_exit(void)
{
	cpuhp_remove_state_nocalls(resctrl_compat_cci_state);
	resctrl_compat_cacheinfo_free();
}
