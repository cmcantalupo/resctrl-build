// SPDX-License-Identifier: GPL-2.0
/*
 * Replacements for the kernel symbols that the copied resctrl and kernfs call
 * but the target kernel does not export. compat/prelude.h renames each symbol,
 * so the target's header declares the replacement with the target's own
 * prototype and the compiler checks every definition here against it. Each
 * comment says how the replacement differs from the kernel's function, and
 * why that is correct for this module.
 */
#include <linux/atomic.h>
#include <linux/bug.h>
#include <linux/cpu.h>
#include <linux/err.h>
#include <linux/fs.h>
#include <linux/jump_label.h>
#include <linux/limits.h>
#include <linux/mutex.h>
#include <linux/pid.h>
#include <linux/sched.h>
#include <linux/sched/task.h>
#include <linux/seq_buf.h>
#include <linux/seq_file.h>
#include <linux/spinlock.h>
#include <linux/xattr.h>
#include <asm/sections.h>
#include <asm/msr.h>
#include <resctrl_compat/linux/resctrl_compat_kernfs.h>

/* Older seq_file.h keeps single_start private to the implementation. */
void *resctrl_compat_single_start(struct seq_file *p, loff_t *pos);

char resctrl_compat_no_rodata[1];

/*
 * A private lock, not the kernel's: it doesn't exclude the kernel's fork.
 * resctrl's task-list walks need only RCU (patch 0004). The task_newtask probe
 * in compat/sched.c takes it for write and resctrl's group moves take it for
 * read (patch 0006), so a new task doesn't keep a removed group's IDs.
 */
DEFINE_RWLOCK(resctrl_compat_tasklist_lock);

/*
 * The kernel's version asks the LSM to label a new kernfs node. The private
 * kernfs gives resctrl's files no LSM labels (docs/security.md, Effects on
 * resctrl's security).
 */
int resctrl_compat_security_kernfs_init_security(struct resctrl_compat_kernfs_node *kn_dir,
						 struct resctrl_compat_kernfs_node *kn)
{
	return 0;
}

/* The kernel's lookup from exported parts; the caller holds rcu_read_lock(). */
struct task_struct *resctrl_compat_find_task_by_vpid(pid_t nr)
{
	return pid_task(find_vpid(nr), PIDTYPE_PID);
}

/* lib/seq_buf.c's seq_buf_vprintf(), unchanged since v5.14. */
int resctrl_compat_seq_buf_vprintf(struct seq_buf *s, const char *fmt, va_list args)
{
	int len;

	WARN_ON(s->size == 0);

	if (s->len < s->size) {
		len = vsnprintf(s->buffer + s->len, s->size - s->len, fmt, args);
		if (s->len + len < s->size) {
			s->len += len;
			return 0;
		}
	}
	seq_buf_set_overflow(s);
	return -1;
}

#ifdef RESCTRL_COMPAT_NEED_SEQ_BUF_PUTS
/* lib/seq_buf.c's seq_buf_puts(), exported since v6.7. */
int resctrl_compat_seq_buf_puts(struct seq_buf *s, const char *str)
{
	/* The trailing NUL must fit but does not count. */
	size_t len = strlen(str) + 1;

	WARN_ON(s->size == 0);

	if (s->len + len <= s->size) {
		memcpy(s->buffer + s->len, str, len);
		s->len += len - 1;
		return 0;
	}
	seq_buf_set_overflow(s);
	return -1;
}
#endif

/*
 * Always true, so resctrl sends an IPI to the task's CPU even when the task
 * isn't running there. The IPI handlers only reload IA32_PQR_ASSOC from
 * current's IDs, so an extra IPI is harmless. The kernel's version reads
 * rq->curr, and resctrl counts on a full barrier between the scheduler's
 * store to rq->curr and its load of the new task's IDs. The module loads them
 * in its sched_switch probe, before that barrier (in context_switch()), so the
 * kernel's answer could miss a task that is switching in with its old IDs.
 * p->on_cpu is set later still.
 */
int resctrl_compat_task_curr(const struct task_struct *p)
{
	return 1;
}

/*
 * As in kernel/jump_label.c, key->enabled is the reference count, and the
 * exported enable and disable flip the branch on the first and last
 * reference. The mutex stands in for jump_label_mutex, which isn't exported:
 * it keeps the count and the flip together. Lock order: cpus_read_lock(),
 * this mutex, jump_label_mutex.
 */
static DEFINE_MUTEX(resctrl_compat_key_mutex);

static bool resctrl_compat_key_get(struct static_key *key)
{
	bool ok = true;
	int v;

	mutex_lock(&resctrl_compat_key_mutex);
	v = atomic_read(&key->enabled);
	if (!v)
		static_key_enable_cpuslocked(key);
	else if (WARN_ON_ONCE(v < 0 || v == INT_MAX))
		ok = false;
	else
		atomic_inc(&key->enabled);
	mutex_unlock(&resctrl_compat_key_mutex);
	return ok;
}

#ifdef RESCTRL_COMPAT_HAVE_STATIC_KEY_INC_RETURNS_BOOL
bool resctrl_compat_static_key_slow_inc_cpuslocked(struct static_key *key)
{
	return resctrl_compat_key_get(key);
}
#else
void resctrl_compat_static_key_slow_inc_cpuslocked(struct static_key *key)
{
	resctrl_compat_key_get(key);
}
#endif

void resctrl_compat_static_key_slow_dec_cpuslocked(struct static_key *key)
{
	int v;

	mutex_lock(&resctrl_compat_key_mutex);
	v = atomic_read(&key->enabled);
	if (v == 1)
		static_key_disable_cpuslocked(key);
	else if (!WARN_ON_ONCE(v < 1))
		atomic_dec(&key->enabled);
	mutex_unlock(&resctrl_compat_key_mutex);
}

/* fs/seq_file.c's single_start(). */
void *resctrl_compat_single_start(struct seq_file *p, loff_t *pos)
{
	return *pos ? NULL : SEQ_START_TOKEN;
}

/*
 * Only kernfs_create_empty_dir() marks a node as an empty directory, and
 * nothing in the module calls it: scripts/check-kernfs-compat.py fails the
 * source sync if the copied resctrl ever does. The kernel's version needs
 * fs/libfs.c's private empty-directory operations.
 */
void resctrl_compat_make_empty_dir_inode(struct inode *inode)
{
	WARN_ON_ONCE(1);
}

/*
 * kernfs keeps the trusted.* and security.* attributes of its files, and
 * user.* where the root allows them (resctrl's doesn't), with these helpers.
 * The module's kernfs stores none: a get finds nothing, a set fails with
 * -EOPNOTSUPP, a list is empty, and there is nothing to free. kernfs calls
 * each of them directly.
 *
 * Three interfaces, chosen by Kbuild's probes of <linux/xattr.h>:
 * simple_xattr_set() returns an int (v6.5 and older), the replaced attribute
 * (v6.6), or takes a cache and a list head too (v7.2). Linux 7.1's lazily
 * allocated store is not supported; its prototypes don't compile here.
 */
#ifdef RESCTRL_COMPAT_HAVE_SIMPLE_XATTR_CACHE
#define RESCTRL_COMPAT_XATTRS struct simple_xattr_cache *cache, struct list_head *xattrs
#define RESCTRL_COMPAT_XATTR_LIST struct list_head *xattrs
#else
#define RESCTRL_COMPAT_XATTRS struct simple_xattrs *xattrs
#define RESCTRL_COMPAT_XATTR_LIST struct simple_xattrs *xattrs
#endif

int resctrl_compat_simple_xattr_get(RESCTRL_COMPAT_XATTRS, const char *name,
				    void *buffer, size_t size)
{
	return -ENODATA;
}

ssize_t resctrl_compat_simple_xattr_list(struct inode *inode, RESCTRL_COMPAT_XATTR_LIST,
					 char *buffer, size_t size)
{
	return 0;
}

#ifdef RESCTRL_COMPAT_HAVE_SIMPLE_XATTR_SET_RETURNS_XATTR
struct simple_xattr *resctrl_compat_simple_xattr_set(RESCTRL_COMPAT_XATTRS, const char *name,
						     const void *value, size_t size,
						     int flags)
{
	return ERR_PTR(-EOPNOTSUPP);
}

void resctrl_compat_simple_xattrs_free(RESCTRL_COMPAT_XATTRS, size_t *freed_space)
{
	if (freed_space)
		*freed_space = 0;
}

/* No set returns an attribute, so none reaches here. */
void resctrl_compat_simple_xattr_free(struct simple_xattr *xattr)
{
	WARN_ON_ONCE(xattr);
}
#else
/* simple_xattrs_init() and simple_xattrs_free() are inline in these headers. */
int resctrl_compat_simple_xattr_set(struct simple_xattrs *xattrs, const char *name,
				    const void *value, size_t size, int flags,
				    ssize_t *removed_size)
{
	if (removed_size)
		*removed_size = -1;
	return -EOPNOTSUPP;
}
#endif

#ifdef RESCTRL_COMPAT_HAVE_SIMPLE_XATTR_CACHE
int resctrl_compat_simple_xattr_set_limited(struct simple_xattr_cache *cache,
					    struct list_head *xattrs,
					    struct simple_xattr_limits *limits,
					    const char *name, const void *value,
					    size_t size, int flags)
{
	return -EOPNOTSUPP;
}

void resctrl_compat_simple_xattr_free_rcu(struct simple_xattr *xattr)
{
	WARN_ON_ONCE(xattr);
}

/* Nothing allocated the cache's table. */
void resctrl_compat_simple_xattr_cache_cleanup(struct simple_xattr_cache *cache)
{
}
#elif defined(RESCTRL_COMPAT_HAVE_SIMPLE_XATTR_SET_RETURNS_XATTR)
void resctrl_compat_simple_xattrs_init(struct simple_xattrs *xattrs)
{
}
#endif

/* arch/x86/lib/msr.c's msr_set_bit() and msr_clear_bit(), exported only to KVM. */
static int resctrl_compat_msr_update_bit(u32 msr, u8 bit, bool set)
{
	u64 old, new;
	int err;

	err = rdmsrq_safe(msr, &old);
	if (err)
		return err;
	new = set ? old | BIT_ULL(bit) : old & ~BIT_ULL(bit);
	if (new == old)
		return 0;
	err = wrmsrq_safe(msr, new);
	return err ? err : 1;
}

int resctrl_compat_msr_set_bit(u32 msr, u8 bit)
{
	return resctrl_compat_msr_update_bit(msr, bit, true);
}

int resctrl_compat_msr_clear_bit(u32 msr, u8 bit)
{
	return resctrl_compat_msr_update_bit(msr, bit, false);
}

#ifdef RESCTRL_COMPAT_NEED_LOCKDEP_ASSERT_CPUS_HELD
/*
 * Only for kernels that don't export it. The kernel's version asserts the
 * hotplug lock to lockdep, and does nothing without CONFIG_LOCKDEP.
 */
void resctrl_compat_lockdep_assert_cpus_held(void)
{
}
#endif
