// SPDX-License-Identifier: GPL-2.0
/* Ordered local task-map checks, not a kernel exec or concurrency test. */
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>

typedef uint32_t u32;
typedef uint64_t u64;
#define GFP_ATOMIC 1
#define GFP_KERNEL 2
#define smp_mb() ((void)0)
#define PF_EXITING 4
#define TASK_NEW 0x800
#define READ_ONCE(value) (value)
#define pr_warn_ratelimited(...) (warnings++)
/* As in compat/prelude.h. */
#define resctrl_compat_task_is_new(t) (READ_ONCE((t)->__state) == TASK_NEW)

_Static_assert(sizeof(unsigned long) == 8, "task-map tests require 64-bit");

struct task_struct {
	unsigned int flags;
	int pid;
	unsigned int __state;
	int exit_state;
};

struct slot {
	unsigned long key;
	void *entry;
};

struct xarray {
	struct slot slots[16];
	bool locked;
};

/* Only the IRQ-safe calls are mocked, as in task_map_harness.c. */
#define XA_FLAGS_LOCK_IRQ 1u
#define DEFINE_XARRAY_FLAGS(name, flags) struct xarray name; \
	_Static_assert((flags) == XA_FLAGS_LOCK_IRQ, "the map's lock is taken in softirq")
static bool fail_store, irqs_off;
static unsigned int stores, warnings;

static unsigned long mock_lock_irqsave(struct xarray *xa)
{
	unsigned long flags = irqs_off;

	assert(!xa->locked);
	xa->locked = true;
	irqs_off = true;
	return flags;
}

static void mock_unlock_irqrestore(struct xarray *xa, unsigned long flags)
{
	assert(xa->locked && irqs_off);
	xa->locked = false;
	irqs_off = flags;
}
#define xa_lock_irqsave(xa, flags) ((flags) = mock_lock_irqsave(xa))
#define xa_unlock_irqrestore(xa, flags) mock_unlock_irqrestore(xa, flags)

static void *xa_mk_value(unsigned long value)
{
	return (void *)((value << 1) | 1);
}

static unsigned long xa_to_value(void *entry)
{
	return (unsigned long)entry >> 1;
}

static int xa_err(void *entry)
{
	return (intptr_t)entry == -ENOMEM ? -ENOMEM : 0;
}

static void *xa_load(struct xarray *xa, unsigned long key)
{
	for (unsigned int i = 0; i < 16; i++)
		if (xa->slots[i].entry && xa->slots[i].key == key)
			return xa->slots[i].entry;
	return NULL;
}

static bool xa_empty(struct xarray *xa)
{
	for (unsigned int i = 0; i < 16; i++)
		if (xa->slots[i].entry)
			return false;
	return true;
}

static int rcu_depth;
#define rcu_read_lock() (rcu_depth++)
#define rcu_read_unlock() (assert(rcu_depth > 0), rcu_depth--)
struct xa_state { struct xarray *xa; unsigned long index; };
#define XA_STATE(name, array, index) struct xa_state name = { array, index }
/* No reservations here: the lockless lookup is xa_load(). */
static void *xas_load(struct xa_state *xas)
{
	assert(rcu_depth > 0);
	return xa_load(xas->xa, xas->index);
}

static void *__xa_store(struct xarray *xa, unsigned long key, void *entry, int gfp)
{
	int empty = -1;

	stores++;
	assert(xa->locked && irqs_off && gfp == GFP_ATOMIC);
	if (fail_store)
		return (void *)(intptr_t)-ENOMEM;
	for (unsigned int i = 0; i < 16; i++) {
		if (!xa->slots[i].entry) {
			empty = i;
		} else if (xa->slots[i].key == key) {
			void *old = xa->slots[i].entry;

			xa->slots[i].entry = entry;
			return old;
		}
	}
	assert(empty >= 0);
	xa->slots[empty] = (struct slot){ key, entry };
	return NULL;
}

/* The map's lifetime rules, including reservations, are checked by task_map_harness.c. */
static int xa_reserve_irq(struct xarray *xa, unsigned long key, int gfp)
{
	(void)key;
	assert(!xa->locked && !irqs_off && gfp == GFP_KERNEL);
	return 0;
}

/* Reservations are not modeled here, so there is never one to drop. */
#define XA_ZERO_ENTRY ((void *)0x2)
static void *xa_cmpxchg_irq(struct xarray *xa, unsigned long key, void *old, void *entry,
			    int gfp)
{
	(void)key;
	assert(!xa->locked && !irqs_off && !gfp && old == XA_ZERO_ENTRY && !entry);
	return NULL;
}

static void __xa_erase(struct xarray *xa, unsigned long key)
{
	assert(xa->locked && irqs_off);
	for (unsigned int i = 0; i < 16; i++)
		if (xa->slots[i].key == key)
			xa->slots[i].entry = NULL;
}

/* The fork probe excludes the walk with the module's tasklist_lock; no threads here. */
static int tasklist_lock;
#define write_lock_irq(lock) (assert(!irqs_off), irqs_off = true, (void)(lock))
#define write_unlock_irq(lock) (assert(irqs_off), irqs_off = false, (void)(lock))
/* copy_process() duplicates current; the new-task probe reads it. */
static struct task_struct *current;
#include "task_helpers.c"

/* create_io_thread()'s flags; vhost_task_create() also passes CLONE_THREAD. */
#define IO_THREAD_FLAGS 0x80810f00UL

static void new_task(struct task_struct *parent, struct task_struct *child,
		     unsigned long clone_flags)
{
	current = parent;
	resctrl_compat_probe_newtask(NULL, child, clone_flags);
	current = NULL;
}

static void check_ids(struct task_struct *task, u32 closid, u32 rmid)
{
	assert(resctrl_compat_task_closid(task) == closid);
	assert(resctrl_compat_task_rmid(task) == rmid);
}

static void exit_task(struct task_struct *task)
{
	task->flags |= PF_EXITING;
	resctrl_compat_probe_exit(NULL, task
#ifdef RESCTRL_COMPAT_HAVE_SCHED_EXIT_GROUP_DEAD
			     , false
#endif
			     );
}

static void check_empty(void)
{
	for (unsigned int i = 0; i < 16; i++)
		assert(!resctrl_compat_task_ids.slots[i].entry);
}

int main(int argc, char **argv)
{
	const struct rlimit no_core = { 0, 0 };
	struct task_struct task = { .pid = 100 }, other = { .pid = 200 };

	assert(!setrlimit(RLIMIT_CORE, &no_core));
	assert(argc == 2);
	if (!strcmp(argv[1], "assignment")) {
		check_ids(&task, 0, 0);
		resctrl_compat_task_set(&task, 31, UINT32_MAX);
		check_ids(&task, 31, UINT32_MAX);
		resctrl_compat_task_set(&task, 0, 7);
		check_ids(&task, 0, 7);
		resctrl_compat_task_set(&task, 2, 0);
		check_ids(&task, 2, 0);
		resctrl_compat_task_set(&task, 0, 0);
		resctrl_compat_task_set(&task, 0, 0);
		check_ids(&task, 0, 0);
	} else if (!strcmp(argv[1], "exec")) {
		struct task_struct reused_tid = { .pid = 100 };

		resctrl_compat_task_set(&task, 2, 7);
		resctrl_compat_task_set(&other, 3, 9);
		/* The old leader exits before de_thread() exchanges the TIDs. */
		exit_task(&other);
		task.pid = 200;
		other.pid = 100;
		check_ids(&task, 2, 7);
		check_ids(&other, 0, 0);
		/* A later task reusing the old number must not inherit its IDs. */
		check_ids(&reused_tid, 0, 0);
		resctrl_compat_task_set(&reused_tid, 4, 11);
		check_ids(&task, 2, 7);
		exit_task(&reused_tid);
		check_ids(&task, 2, 7);
		exit_task(&task);
	} else if (!strcmp(argv[1], "reset-renumbered")) {
		resctrl_compat_task_set(&task, 2, 7);
		task.pid = 300;
		resctrl_compat_task_set(&task, 0, 0);
		check_ids(&task, 0, 0);
	} else if (!strcmp(argv[1], "exit-renumbered")) {
		resctrl_compat_task_set(&task, 2, 7);
		task.pid = 300;
		exit_task(&task);
		check_ids(&task, 0, 0);
	} else if (!strcmp(argv[1], "free-renumbered")) {
		resctrl_compat_task_set(&task, 2, 7);
		resctrl_compat_task_set(&other, 3, 9);
		task.pid = 300;
		resctrl_compat_probe_free(NULL, &task);
		check_ids(&task, 0, 0);
		check_ids(&other, 3, 9);
		exit_task(&other);
	} else if (!strcmp(argv[1], "fork-renumbered")) {
		new_task(&task, &other, 0);
		assert(!stores);
		resctrl_compat_task_set(&task, 2, 7);
		task.pid = 300;
		new_task(&task, &other, 0);
		check_ids(&other, 2, 7);
		resctrl_compat_task_set(&task, 3, 9);
		check_ids(&other, 2, 7);
		exit_task(&task);
		check_ids(&other, 2, 7);
		exit_task(&other);
	} else if (!strcmp(argv[1], "io-worker")) {
		struct task_struct sqpoll = { .pid = 101 }, worker = { .pid = 102 };

		/* Workers fire no sched_process_fork; task_newtask is their only event. */
		resctrl_compat_task_set(&task, 2, 7);
		new_task(&task, &sqpoll, IO_THREAD_FLAGS);
		check_ids(&sqpoll, 2, 7);
		/* The new task copies current, not the task that owns the ring. */
		resctrl_compat_task_set(&sqpoll, 3, 9);
		new_task(&task, &worker, IO_THREAD_FLAGS);
		check_ids(&worker, 2, 7);
		/* A worker at a stale address of a removed task starts with its creator. */
		exit_task(&worker);
		resctrl_compat_task_set(&worker, 4, 11);
		resctrl_compat_task_set(&task, 0, 0);
		worker.flags = 0;
		new_task(&task, &worker, IO_THREAD_FLAGS);
		check_ids(&worker, 0, 0);
		exit_task(&sqpoll);
		exit_task(&worker);
	} else if (!strcmp(argv[1], "exiting-move")) {
		resctrl_compat_task_set(&task, 2, 7);
		task.flags |= PF_EXITING;
		/* Before the exit callback, preserve a requested nonzero parent. */
		resctrl_compat_task_set(&task, 2, 9);
		check_ids(&task, 2, 9);
		resctrl_compat_task_set(&task, 0, 0);
		check_ids(&task, 0, 0);
		exit_task(&task);
	} else if (!strcmp(argv[1], "allocation")) {
		resctrl_compat_task_set(&task, 2, 7);
		fail_store = true;
		resctrl_compat_task_set(&task, 3, 9);
		check_ids(&task, 2, 7);
		resctrl_compat_task_set(&other, 3, 9);
		check_ids(&other, 0, 0);
		assert(warnings == 2);
		resctrl_compat_task_set(&task, 0, 0);
		check_ids(&task, 0, 0);
		assert(stores == 3);
	} else {
		abort();
	}
	/* Includes the original key: resetting the new TID must not orphan it. */
	check_empty();
	assert(!resctrl_compat_task_ids.locked && !irqs_off);
	assert(warnings == (!strcmp(argv[1], "allocation") ? 2U : 0U));
	return 0;
}
