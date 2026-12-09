/* SPDX-License-Identifier: GPL-2.0 */
/* Force-included ahead of every vendored and compat source file. */
#ifndef _RESCTRL_COMPAT_PRELUDE_H
#define _RESCTRL_COMPAT_PRELUDE_H

/* Upstream Kconfig choices, decoupled from the target kernel's autoconf.h. */
#define RESCTRL_COMPAT_CONFIG_ARCH_HAS_CPU_RESCTRL 1
#define RESCTRL_COMPAT_CONFIG_KERNFS 1
#define RESCTRL_COMPAT_CONFIG_RESCTRL_FS 1
#define RESCTRL_COMPAT_CONFIG_X86_CPU_RESCTRL 1
#define RESCTRL_COMPAT_CONFIG_X86_CPU_RESCTRL_INTEL_AET 1
/* Off: RESCTRL_FS_PSEUDO_LOCK, PROC_CPU_RESCTRL, RESCTRL_RMID_DEPENDS_ON_CLOSID */

/* Free while loaded: compat/module.c hides the kernel's own resctrl type. */
#define RESCTRL_COMPAT_FS_NAME "resctrl"

/*
 * rename.py turns upstream's late_initcall(), __exitcall() and __setup() into
 * these, so compat/module.c decides the order.
 */
int resctrl_compat_upstream_init(void);
void resctrl_compat_upstream_exit(void);
int resctrl_compat_upstream_setup(char *str);
#define resctrl_compat_late_initcall(fn) \
	int __init resctrl_compat_upstream_init(void) { return fn(); }
#define resctrl_compat_exitcall(fn) \
	void __exit resctrl_compat_upstream_exit(void) { fn(); }
#define resctrl_compat_setup(str, fn) \
	int __init resctrl_compat_upstream_setup(char *s) { return fn(s); }

/* Called from patches/. */
int resctrl_compat_create_mount_point(void);
void resctrl_compat_remove_mount_point(void);
int resctrl_compat_check_builtin_unmounted(void);

/*
 * Task CLOSID/RMID storage behind patched <resctrl_compat/asm/resctrl.h>. The
 * kernel's own fields when it has them (fork copies them), else compat/sched.c.
 * CONFIG_INTEL_RDT is the older guard for both fields; the allocation-only
 * CONFIG_INTEL_RDT_A does not provide RMID.
 */
#if (defined(CONFIG_X86_CPU_RESCTRL) || defined(CONFIG_INTEL_RDT)) && \
	!defined(RESCTRL_COMPAT_FORCE_TASK_MAP)
#define RESCTRL_COMPAT_USE_TASK_FIELDS
#define RESCTRL_COMPAT_TASK_STORAGE "task_struct"
#define resctrl_compat_task_closid(t) READ_ONCE((t)->closid)
#define resctrl_compat_task_rmid(t) READ_ONCE((t)->rmid)
/* Both IDs for the context switch; the two fields are read as before. */
#define resctrl_compat_task_get_ids(t, c, r) \
	do { *(c) = READ_ONCE((t)->closid); *(r) = READ_ONCE((t)->rmid); } while (0)
#define resctrl_compat_task_set(t, c, r) \
	do { WRITE_ONCE((t)->closid, (c)); WRITE_ONCE((t)->rmid, (r)); } while (0)
#else
#define RESCTRL_COMPAT_TASK_STORAGE "xarray"
struct task_struct;
unsigned int resctrl_compat_task_closid(struct task_struct *t);
unsigned int resctrl_compat_task_rmid(struct task_struct *t);
/* One lookup for both IDs: the context switch needs them together. */
void resctrl_compat_task_get_ids(struct task_struct *t, unsigned int *closid, unsigned int *rmid);
void resctrl_compat_task_set(struct task_struct *t, unsigned int closid, unsigned int rmid);
#endif
struct task_struct;
/* May sleep: reserves the memory that a later set() or task_moved() of the task needs. */
int resctrl_compat_task_reserve(struct task_struct *t);
/* Not yet woken, so possibly not yet seen by the task_newtask probe. v5.14 renamed state. */
#ifdef RESCTRL_COMPAT_HAVE_TASK_UNDERSCORE_STATE
#define resctrl_compat_task_is_new(t) (READ_ONCE((t)->__state) == TASK_NEW)
#else
#define resctrl_compat_task_is_new(t) (READ_ONCE((t)->state) == TASK_NEW)
#endif
/* A tasks write moved t; the task_newtask probe keeps the move. */
void resctrl_compat_task_moved(struct task_struct *t);
int resctrl_compat_sched_init(void);
void resctrl_compat_sched_exit(void);

struct cpu_cacheinfo;
struct cpu_cacheinfo *resctrl_compat_get_cpu_cacheinfo(unsigned int cpu);
int resctrl_compat_cacheinfo_init(void);
void resctrl_compat_cacheinfo_exit(void);

struct resctrl_compat_kernfs_node;
int resctrl_compat_security_kernfs_init_security(struct resctrl_compat_kernfs_node *kn_dir,
						 struct resctrl_compat_kernfs_node *kn);

#ifdef RESCTRL_COMPAT_HAVE_PMT_FEATURE_API
#define RESCTRL_COMPAT_PMT_DISCOVERY "PMT feature-group API"
#else
#define RESCTRL_COMPAT_PMT_DISCOVERY "PCI DVSEC"
#define intel_pmt_get_regions_by_feature resctrl_compat_pmt_get_regions_by_feature
#define intel_pmt_put_feature_group resctrl_compat_pmt_put_feature_group
#endif

#ifdef RESCTRL_COMPAT_STUBS
/*
 * Non-exported kernel symbols, redirected to compat/stubs.c. Each define
 * renames the kernel header's declaration and every caller consistently.
 */
#define get_cpu_cacheinfo resctrl_compat_get_cpu_cacheinfo
#define find_task_by_vpid resctrl_compat_find_task_by_vpid
#define seq_buf_vprintf resctrl_compat_seq_buf_vprintf
#define task_curr resctrl_compat_task_curr
#define tasklist_lock resctrl_compat_tasklist_lock
#define static_key_slow_inc_cpuslocked resctrl_compat_static_key_slow_inc_cpuslocked
#define static_key_slow_dec_cpuslocked resctrl_compat_static_key_slow_dec_cpuslocked
#define single_start resctrl_compat_single_start
#define make_empty_dir_inode resctrl_compat_make_empty_dir_inode
#define simple_xattrs_init resctrl_compat_simple_xattrs_init
#define simple_xattrs_free resctrl_compat_simple_xattrs_free
#define simple_xattr_free resctrl_compat_simple_xattr_free
#define simple_xattr_get resctrl_compat_simple_xattr_get
#define simple_xattr_set resctrl_compat_simple_xattr_set
#define simple_xattr_list resctrl_compat_simple_xattr_list
/* v7.2 */
#define simple_xattr_set_limited resctrl_compat_simple_xattr_set_limited
#define simple_xattr_free_rcu resctrl_compat_simple_xattr_free_rcu
#define simple_xattr_cache_cleanup resctrl_compat_simple_xattr_cache_cleanup
#ifdef RESCTRL_COMPAT_NEED_SEQ_BUF_PUTS			/* exported since v6.7 */
#define seq_buf_puts resctrl_compat_seq_buf_puts
#endif
/* Exported only to kvm modules. */
#define msr_set_bit resctrl_compat_msr_set_bit
#define msr_clear_bit resctrl_compat_msr_clear_bit
/* Exported since v6.15, and by RHEL's and SUSE's older kernels. */
#ifdef RESCTRL_COMPAT_NEED_LOCKDEP_ASSERT_CPUS_HELD
#define lockdep_assert_cpus_held resctrl_compat_lockdep_assert_cpus_held
#endif
/* An empty range: is_kernel_rodata() is always false in module context. */
#define __start_rodata resctrl_compat_no_rodata
#define __end_rodata resctrl_compat_no_rodata
#endif

/* Last: it includes kernel headers, which must see the redirects above. */
#include "kcompat.h"

#endif
