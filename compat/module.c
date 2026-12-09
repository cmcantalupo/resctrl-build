// SPDX-License-Identifier: GPL-2.0
/* Module entry: the private kernfs and cacheinfo first, then upstream resctrl. */
#undef pr_fmt
#define pr_fmt(fmt) KBUILD_MODNAME ": " fmt

#include <linux/fs.h>
#include <linux/kernfs.h>
#include <linux/module.h>
#include <linux/moduleparam.h>
#include <linux/rcupdate.h>
#include <linux/slab.h>
#include <linux/string.h>
#include <linux/sysfs.h>
#include <linux/utsname.h>
#include <generated/utsrelease.h>
#include <asm/processor.h>
#include "../upstream/fs/kernfs/kernfs-internal.h"

static char *rdt;
module_param(rdt, charp, 0444);
MODULE_PARM_DESC(rdt, "Options in the syntax of the rdt= boot parameter, e.g. \"perf\"");

/* Upstream core.c; the kernel calls its own copy at boot. */
void resctrl_cpu_detect(struct cpuinfo_x86 *c);

static bool resctrl_compat_own_mount_point;

/* The kernel's resctrl type, unregistered while this module is loaded. */
static struct file_system_type *resctrl_compat_builtin_fs;

int resctrl_compat_create_mount_point(void)
{
	struct kernfs_node *kn = kernfs_find_and_get(fs_kobj->sd, "resctrl");
	int ret;

	/* From a built-in resctrl or an earlier load; upstream never removes it. */
	if (kn) {
		kernfs_put(kn);
		return 0;
	}
	ret = sysfs_create_mount_point(fs_kobj, "resctrl");
	resctrl_compat_own_mount_point = !ret;
	return ret;
}

void resctrl_compat_remove_mount_point(void)
{
	if (resctrl_compat_own_mount_point)
		sysfs_remove_mount_point(fs_kobj, "resctrl");
	resctrl_compat_own_mount_point = false;
}

static void resctrl_compat_count_super(struct super_block *sb, void *count)
{
	(*(int *)count)++;
}

/* Catches a mount of the kernel's resctrl that began before it was hidden. */
int resctrl_compat_check_builtin_unmounted(void)
{
	int count = 0;

	if (resctrl_compat_builtin_fs)
		iterate_supers_type(resctrl_compat_builtin_fs, resctrl_compat_count_super, &count);
	if (count) {
		pr_err("the kernel's resctrl is mounted; unmount it first\n");
		return -EBUSY;
	}
	return 0;
}

static void resctrl_compat_restore_builtin(void)
{
	if (!resctrl_compat_builtin_fs)
		return;
	if (register_filesystem(resctrl_compat_builtin_fs))
		pr_err("could not register the kernel's resctrl type again\n");
	module_put(resctrl_compat_builtin_fs->owner);
	resctrl_compat_builtin_fs = NULL;
}

/*
 * Both would program IA32_PQR_ASSOC, QM_EVTSEL and the same task fields, and
 * unloading this module zeroes IA32_PQR_ASSOC on every CPU.
 */
static int resctrl_compat_hide_builtin(void)
{
	struct file_system_type *fs = get_fs_type("resctrl");
	int ret;

	if (!fs)
		return 0;
	/* Only the built-in type: never another build's (RESCTRL_MODNAME). */
	if (fs->owner) {
		pr_err("module %s already registers filesystem type resctrl\n",
		       module_name(fs->owner));
		module_put(fs->owner);
		return -EBUSY;
	}
	ret = unregister_filesystem(fs);
	if (ret) {
		module_put(fs->owner);
		return ret;
	}
	resctrl_compat_builtin_fs = fs;

	/* Checked after hiding, so no new mount can slip in between. */
	ret = resctrl_compat_check_builtin_unmounted();
	if (ret)
		resctrl_compat_restore_builtin();
	else
		pr_info("replacing the kernel's resctrl filesystem type until unload\n");
	return ret;
}

/*
 * The loader ignores the release in vermagic with CONFIG_MODVERSIONS, so a
 * weak-updates link could load another kernel's build.
 */
static int resctrl_compat_check_release(const char *built, const char *running)
{
	if (!strcmp(built, running))
		return 0;
	pr_err("built for kernel %s but this is kernel %s; install or build the module for this kernel\n",
	       built, running);
	return -ENOEXEC;
}

/* Upstream kernfs is built in and has no teardown. */
static void resctrl_compat_destroy_kernfs(void)
{
	/* kernfs frees nodes and roots with call_rcu() and kfree_rcu(). */
	rcu_barrier();
	kmem_cache_destroy(resctrl_compat_kernfs_iattrs_cache);
	kmem_cache_destroy(resctrl_compat_kernfs_node_cache);
#ifdef RESCTRL_COMPAT_HAVE_KERNFS_LOCKS
	kfree(resctrl_compat_kernfs_locks);
#endif
}

static int __init resctrl_compat_init(void)
{
	char *opts;
	int ret;

	ret = resctrl_compat_check_release(UTS_RELEASE, init_utsname()->release);
	if (ret)
		return ret;

	/* compat/kcompat.h aliases AMD-only feature bits on older kernels. */
	if (boot_cpu_data.x86_vendor != X86_VENDOR_INTEL)
		return -ENODEV;

	/* Before v7.0 the fork probe runs with preemption off, where RT locks sleep. */
	if (IS_ENABLED(CONFIG_PREEMPT_RT)) {
		pr_err("real-time (PREEMPT_RT) kernels are not supported\n");
		return -EOPNOTSUPP;
	}

#ifndef RESCTRL_COMPAT_HAVE_KERNFS_SHOW
	/* The old-kernfs stub cannot toggle BMEC file visibility. */
	if (boot_cpu_has(X86_FEATURE_BMEC)) {
		pr_err("BMEC requires private kernfs with kernfs_show()\n");
		return -EOPNOTSUPP;
	}
#endif

	ret = resctrl_compat_hide_builtin();
	if (ret)
		return ret;

	resctrl_compat_kernfs_init();
	if (!resctrl_compat_kernfs_node_cache || !resctrl_compat_kernfs_iattrs_cache) {
		ret = -ENOMEM;
		goto err_kernfs;
	}
#ifdef RESCTRL_COMPAT_HAVE_KERNFS_LOCKS
	if (!resctrl_compat_kernfs_locks) {
		ret = -ENOMEM;
		goto err_kernfs;
	}
#endif

	ret = resctrl_compat_cacheinfo_init();
	if (ret)
		goto err_kernfs;

	/* Before upstream init: the filesystem can be mounted once registered. */
	ret = resctrl_compat_sched_init();
	if (ret)
		goto err_cacheinfo;

	if (rdt) {
		opts = kstrdup(rdt, GFP_KERNEL);
		if (!opts) {
			ret = -ENOMEM;
			goto err_sched;
		}
		resctrl_compat_upstream_setup(opts);
		kfree(opts);
	}

	/* Without its own resctrl the kernel never reads CPUID leaf 0xF (num_rmid 0). */
	if (!IS_ENABLED(CONFIG_X86_CPU_RESCTRL))
		resctrl_cpu_detect(&boot_cpu_data);

	ret = resctrl_compat_upstream_init();
	if (ret)
		goto err_sched;

	pr_info("resctrl %s, kernfs %s, filesystem type %s, task ids in %s, AET via %s\n",
		RESCTRL_BUILD_UPSTREAM, RESCTRL_BUILD_KERNFS, RESCTRL_COMPAT_FS_NAME,
		RESCTRL_COMPAT_TASK_STORAGE, RESCTRL_COMPAT_PMT_DISCOVERY);
	return 0;

err_sched:
	resctrl_compat_sched_exit();
err_cacheinfo:
	resctrl_compat_cacheinfo_exit();
err_kernfs:
	resctrl_compat_destroy_kernfs();
	resctrl_compat_restore_builtin();
	return ret;
}

static void __exit resctrl_compat_exit(void)
{
	resctrl_compat_upstream_exit();
	resctrl_compat_sched_exit();
	resctrl_compat_cacheinfo_exit();
	resctrl_compat_destroy_kernfs();
	resctrl_compat_restore_builtin();
}

module_init(resctrl_compat_init);
module_exit(resctrl_compat_exit);

MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("upstream resctrl built for this kernel by resctrl-build");
