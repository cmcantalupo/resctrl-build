// SPDX-License-Identifier: GPL-2.0
/*
 * The real task-map code of compat/sched.c (setter, reserve, and the new-task,
 * exit and free probes) against a mocked XArray. This checks the lifetime rules
 * of the fallback and that every write takes the map's lock with interrupts
 * off, not the kernel's XArray or its concurrency.
 */
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef uint32_t u32;
typedef unsigned int gfp_t;

#define GFP_ATOMIC 1u
#define GFP_KERNEL 2u
#define EXIT_ZOMBIE 0x20
#define TASK_NEW 0x800
#define READ_ONCE(x) (*(volatile __typeof__(x) *)&(x))
#define smp_mb() __sync_synchronize()
#define RESCTRL_COMPAT_HAVE_SCHED_EXIT_GROUP_DEAD 1
/* As in compat/prelude.h. */
#define resctrl_compat_task_is_new(t) (READ_ONCE((t)->__state) == TASK_NEW)

struct task_struct {
	int pid;
	unsigned int __state;
	int exit_state;
};

static int warnings;
#define pr_warn_ratelimited(...) (warnings++)

/* A tiny XArray: a key may hold a value, a reservation (reads as empty), or nothing. */
#define XA_ZERO ((void *)0x2)
#define XA_FLAGS_LOCK_IRQ 1u
struct xarray {
	struct { unsigned long key; void *val; bool used; } slot[32];
	bool fail_atomic, fail_kernel;
	bool locked;
};
/*
 * Only the IRQ-safe interface is mocked: a plain xa_store(), xa_erase() or
 * xa_reserve(), or a map without the IRQ lock type, does not compile.
 */
#define DEFINE_XARRAY_FLAGS(name, flags) struct xarray name; \
	_Static_assert((flags) == XA_FLAGS_LOCK_IRQ, "the map's lock is taken in softirq")
#define xa_mk_value(v) ((void *)(((unsigned long)(v) << 1) | 1))
#define xa_to_value(e) ((unsigned long)(e) >> 1)

/* This CPU's interrupts; the free probe takes the map's lock in softirq. */
static bool irqs_off;
static unsigned int locks;
/* Runs as the next lock is taken: another CPU's critical section came first. */
static void (*lock_hook)(void);

static unsigned long mock_lock_irqsave(struct xarray *xa)
{
	unsigned long flags = irqs_off;

	if (lock_hook) {
		void (*hook)(void) = lock_hook;

		lock_hook = NULL;
		hook();
	}
	assert(!xa->locked);
	xa->locked = true;
	irqs_off = true;
	locks++;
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

static void *xa_mk_err(int error) { return (void *)(unsigned long)(long)error; }
static int xa_err(void *entry)
{
	return (unsigned long)entry >= (unsigned long)-4095L ? (int)(long)entry : 0;
}

static __typeof__(((struct xarray *)0)->slot[0]) *xa_find(struct xarray *xa, unsigned long key)
{
	for (size_t i = 0; i < 32; i++)
		if (xa->slot[i].used && xa->slot[i].key == key)
			return &xa->slot[i];
	return NULL;
}

static __typeof__(((struct xarray *)0)->slot[0]) *xa_insert(struct xarray *xa, unsigned long key)
{
	for (size_t i = 0; i < 32; i++) {
		if (!xa->slot[i].used) {
			xa->slot[i].used = true;
			xa->slot[i].key = key;
			return &xa->slot[i];
		}
	}
	assert(!"mock xarray full");
	return NULL;
}

static void *xa_load(struct xarray *xa, unsigned long key)
{
	__typeof__(xa->slot[0]) *slot = xa_find(xa, key);

	return slot && slot->val != XA_ZERO ? slot->val : NULL;
}

static int rcu_depth;
#define rcu_read_lock() (rcu_depth++)
#define rcu_read_unlock() (assert(rcu_depth > 0), rcu_depth--)
struct xa_state { struct xarray *xa; unsigned long index; };
#define XA_STATE(name, array, index) struct xa_state name = { array, index }

/* The lockless lookup: a reservation reads as XA_ZERO_ENTRY, not as empty. */
static void *xas_load(struct xa_state *xas)
{
	__typeof__(xas->xa->slot[0]) *slot = xa_find(xas->xa, xas->index);

	assert(rcu_depth > 0);
	return slot ? slot->val : NULL;
}

/* A reservation makes the array non-empty, as in the kernel. */
static bool xa_empty(struct xarray *xa)
{
	for (size_t i = 0; i < 32; i++)
		if (xa->slot[i].used)
			return false;
	return true;
}

static unsigned int stores;

static void *__xa_store(struct xarray *xa, unsigned long key, void *entry, gfp_t gfp)
{
	__typeof__(xa->slot[0]) *slot;

	/* Under the lock with interrupts off, an allocation must not sleep. */
	assert(xa->locked && irqs_off && gfp == GFP_ATOMIC);
	stores++;
	slot = xa_find(xa, key);
	if (!slot) {
		/* A new slot needs memory; a replaced or reserved one does not. */
		if (xa->fail_atomic)
			return xa_mk_err(-ENOMEM);
		slot = xa_insert(xa, key);
	}
	slot->val = entry;
	return NULL;
}

static void *__xa_erase(struct xarray *xa, unsigned long key)
{
	__typeof__(xa->slot[0]) *slot = xa_find(xa, key);
	void *old;

	assert(xa->locked && irqs_off);
	if (!slot)
		return NULL;
	old = slot->val == XA_ZERO ? NULL : slot->val;
	slot->used = false;
	return old;
}

/* Takes the lock with xa_lock_irq() and may sleep: interrupts must be on. */
static void (*reserve_hook)(void);
/* If set, the hook runs only when reserving in this array. */
static struct xarray *reserve_hook_xa;
static int xa_reserve_irq(struct xarray *xa, unsigned long key, gfp_t gfp)
{
	assert(!xa->locked && !irqs_off && gfp == GFP_KERNEL);
	/* Runs as the call starts, and while its allocation sleeps. */
	if (reserve_hook && (!reserve_hook_xa || reserve_hook_xa == xa)) {
		void (*hook)(void) = reserve_hook;

		reserve_hook = NULL;
		hook();
	}
	if (xa_find(xa, key))
		return 0;
	if (xa->fail_kernel)
		return -ENOMEM;
	xa_insert(xa, key)->val = XA_ZERO;
	return 0;
}

/* Takes the lock with xa_lock_irq(); here only to drop a reservation. */
#define XA_ZERO_ENTRY XA_ZERO
static void *xa_cmpxchg_irq(struct xarray *xa, unsigned long key, void *old, void *entry,
			    gfp_t gfp)
{
	__typeof__(xa->slot[0]) *slot = xa_find(xa, key);
	void *curr = slot ? slot->val : NULL;

	assert(!xa->locked && !irqs_off && !gfp && old == XA_ZERO && !entry);
	if (slot && curr == old)
		slot->used = false;
	return curr == XA_ZERO ? NULL : curr;
}

/* The map code of compat/sched.c, between its markers, unmodified. */
/* The fork probe excludes the walk with the module's tasklist_lock; no threads here. */
static int tasklist_lock;
#define write_lock_irq(lock) (assert(!irqs_off), irqs_off = true, (void)(lock))
#define write_unlock_irq(lock) (assert(irqs_off), irqs_off = false, (void)(lock))
/* copy_process() duplicates current; the new-task probe reads it. */
static struct task_struct *current;
#include "task_map.c"

static struct task_struct task, other;

static void new_task(struct task_struct *parent, struct task_struct *child)
{
	current = parent;
	resctrl_compat_probe_newtask(NULL, child, 0);
	current = NULL;
}

static unsigned int closid_of(struct task_struct *t) { return resctrl_compat_task_closid(t); }
static unsigned int rmid_of(struct task_struct *t) { return resctrl_compat_task_rmid(t); }
static void probe_exit(struct task_struct *t) { resctrl_compat_probe_exit(NULL, t, false); }
static bool has_slot(struct task_struct *t) { return xa_find(&resctrl_compat_task_ids, (unsigned long)t); }
static bool has_move_slot(struct task_struct *t)
{
	return xa_find(&resctrl_compat_new_task_moves, (unsigned long)t);
}

/* A tasks write: reserve, then set and record under tasklist_lock for read. */
static int tasks_write(struct task_struct *t, u32 closid, u32 rmid)
{
	int ret = resctrl_compat_task_reserve(t);

	if (ret)
		return ret;
	resctrl_compat_task_set(t, closid, rmid);
	resctrl_compat_task_moved(t);
	return 0;
}

/* The task is woken, runs, exits and is reaped while its slot is reserved. */
static void wake_and_reap(void)
{
	other.__state = 0;
	other.exit_state = EXIT_ZOMBIE;
	resctrl_compat_probe_free(NULL, &other);
}

/* The task becomes a zombie and is reaped between the setter's check and its store. */
static void reap_before_store(void)
{
	task.exit_state = EXIT_ZOMBIE;
	resctrl_compat_probe_free(NULL, &task);
}

/* The task becomes a zombie at the store, before the setter's re-check. */
static void zombie_at_store(void)
{
	task.exit_state = EXIT_ZOMBIE;
}

int main(int argc, char **argv)
{
	unsigned int closid, rmid;

	assert(argc == 2);
	task.pid = 100;
	other.pid = 200;

	if (!strcmp(argv[1], "roundtrip")) {
		resctrl_compat_task_set(&task, 3, 7);
		assert(closid_of(&task) == 3 && rmid_of(&task) == 7);
		resctrl_compat_task_get_ids(&task, &closid, &rmid);
		assert(closid == 3 && rmid == 7);
		resctrl_compat_task_set(&task, 0, 0);
		assert(!closid_of(&task) && !rmid_of(&task) && !has_slot(&task));
	} else if (!strcmp(argv[1], "zombie-setter-records-nothing")) {
		/* A reference holder writing to a zombie must not leave an entry behind. */
		task.exit_state = EXIT_ZOMBIE;
		resctrl_compat_task_set(&task, 3, 7);
		assert(!has_slot(&task) && !closid_of(&task));
		/* Not even an allocation that is erased again. */
		assert(!stores);
		/* And it clears one that an earlier setter left. */
		task.exit_state = 0;
		resctrl_compat_task_set(&task, 3, 7);
		task.exit_state = EXIT_ZOMBIE;
		resctrl_compat_task_set(&task, 4, 8);
		assert(!has_slot(&task));
	} else if (!strcmp(argv[1], "exiting-task-keeps-honoring-setters")) {
		/* Exiting but still running (no exit_state yet): the move still takes effect. */
		resctrl_compat_task_set(&task, 3, 7);
		resctrl_compat_task_set(&task, 5, 9);
		assert(closid_of(&task) == 5 && rmid_of(&task) == 9);
		probe_exit(&task);
		assert(!has_slot(&task));
	} else if (!strcmp(argv[1], "reaped-between-check-and-store")) {
		lock_hook = reap_before_store;
		resctrl_compat_task_set(&task, 3, 7);
		assert(!lock_hook && !has_slot(&task) && !closid_of(&task));
	} else if (!strcmp(argv[1], "zombie-after-store-is-erased")) {
		lock_hook = zombie_at_store;
		resctrl_compat_task_set(&task, 3, 7);
		assert(!lock_hook && stores == 1 && !has_slot(&task));
	} else if (!strcmp(argv[1], "free-erases-the-entry")) {
		resctrl_compat_task_set(&task, 3, 7);
		resctrl_compat_task_set(&other, 4, 8);
		resctrl_compat_probe_free(NULL, &task);
		assert(!has_slot(&task) && closid_of(&other) == 4);
	} else if (!strcmp(argv[1], "fork-inherits")) {
		resctrl_compat_task_set(&task, 3, 7);
		new_task(&task, &other);
		assert(closid_of(&other) == 3 && rmid_of(&other) == 7);
	} else if (!strcmp(argv[1], "fork-clears-a-stale-entry")) {
		/* The child's address was used by a task whose entry came back late. */
		resctrl_compat_task_set(&other, 9, 9);
		new_task(&task, &other);
		assert(!has_slot(&other) && !closid_of(&other));
		/* An ungrouped parent and a clean child cost no store. */
		new_task(&task, &other);
		assert(!has_slot(&other));
	} else if (!strcmp(argv[1], "reserve-makes-the-set-allocation-free")) {
		resctrl_compat_task_reserve(&task);
		assert(has_slot(&task) && !closid_of(&task));
		resctrl_compat_task_ids.fail_atomic = true;
		resctrl_compat_task_set(&task, 3, 7);
		assert(closid_of(&task) == 3 && rmid_of(&task) == 7 && !warnings);
	} else if (!strcmp(argv[1], "reserve-failure-is-reported")) {
		resctrl_compat_task_ids.fail_kernel = true;
		assert(resctrl_compat_task_reserve(&task) == -ENOMEM);
		assert(!has_slot(&task));
		/* An existing entry needs no memory, and neither does a zombie. */
		resctrl_compat_task_ids.fail_kernel = false;
		resctrl_compat_task_set(&task, 3, 7);
		resctrl_compat_task_ids.fail_kernel = true;
		assert(!resctrl_compat_task_reserve(&task));
		task.exit_state = EXIT_ZOMBIE;
		other.exit_state = EXIT_ZOMBIE;
		assert(!resctrl_compat_task_reserve(&other) && !has_slot(&other));
	} else if (!strcmp(argv[1], "unreserved-failure-warns-and-records-nothing")) {
		resctrl_compat_task_ids.fail_atomic = true;
		resctrl_compat_task_set(&task, 3, 7);
		assert(warnings == 1 && !has_slot(&task) && !closid_of(&task));
	} else if (!strcmp(argv[1], "free-erases-an-unused-reservation")) {
		resctrl_compat_task_reserve(&task);
		assert(has_slot(&task));
		resctrl_compat_probe_free(NULL, &task);
		assert(!has_slot(&task));
	} else if (!strcmp(argv[1], "reaped-while-reserving")) {
		/* The free probe ran before the slot existed: none may outlive the task. */
		reserve_hook = reap_before_store;
		assert(!resctrl_compat_task_reserve(&task));
		assert(!reserve_hook && !has_slot(&task));
	} else if (!strcmp(argv[1], "zombie-while-reserving-keeps-its-entry")) {
		/* Only the reservation is dropped; the free probe erases the entry. */
		resctrl_compat_task_set(&task, 3, 7);
		reserve_hook = zombie_at_store;
		assert(!resctrl_compat_task_reserve(&task));
		assert(!reserve_hook && closid_of(&task) == 3 && rmid_of(&task) == 7);
		resctrl_compat_probe_free(NULL, &task);
		assert(!has_slot(&task));
	} else if (!strcmp(argv[1], "every-write-locks-with-interrupts-off")) {
		/* The mocks check the lock and interrupts at each write; count the locks. */
		resctrl_compat_task_reserve(&task);
		assert(!locks);
		resctrl_compat_task_set(&task, 3, 7);
		assert(locks == 1 && !irqs_off);
		/* Under write_lock_irq(): the store must leave interrupts off. */
		new_task(&task, &other);
		assert(locks == 2 && !irqs_off && closid_of(&other) == 3);
		probe_exit(&other);
		other.exit_state = EXIT_ZOMBIE;
		resctrl_compat_probe_free(NULL, &other);
		assert(locks == 4 && !irqs_off && !has_slot(&other));
	} else if (!strcmp(argv[1], "new-task-move-is-kept")) {
		/* other is linked and visible, not yet past task_newtask. */
		resctrl_compat_task_set(&task, 3, 7);
		other.__state = TASK_NEW;
		/* The reservation makes the record allocation-free. */
		resctrl_compat_new_task_moves.fail_atomic = true;
		assert(!tasks_write(&other, 4, 8));
		assert(has_move_slot(&other));
		new_task(&task, &other);
		assert(closid_of(&other) == 4 && rmid_of(&other) == 8);
		other.__state = 0;
		other.exit_state = EXIT_ZOMBIE;
		resctrl_compat_probe_free(NULL, &other);
		assert(!has_slot(&other) && !has_move_slot(&other));
	} else if (!strcmp(argv[1], "new-task-move-to-default-is-kept")) {
		resctrl_compat_task_set(&task, 3, 7);
		other.__state = TASK_NEW;
		assert(!tasks_write(&other, 0, 0));
		new_task(&task, &other);
		assert(!closid_of(&other) && !has_slot(&other));
		/* The record stays until the task is reaped, also past task_newtask. */
		assert(has_move_slot(&other));
		other.__state = 0;
		other.exit_state = EXIT_ZOMBIE;
		resctrl_compat_probe_free(NULL, &other);
		assert(!has_move_slot(&other));
	} else if (!strcmp(argv[1], "a-woken-task-is-not-recorded")) {
		resctrl_compat_task_set(&task, 3, 7);
		assert(!tasks_write(&other, 4, 8));
		assert(!has_move_slot(&other) && xa_empty(&resctrl_compat_new_task_moves));
		/* A fork's later copy still applies to an unrecorded address. */
		new_task(&task, &other);
		assert(closid_of(&other) == 3 && rmid_of(&other) == 7);
	} else if (!strcmp(argv[1], "a-move-record-failure-is-reported")) {
		other.__state = TASK_NEW;
		resctrl_compat_new_task_moves.fail_kernel = true;
		assert(tasks_write(&other, 4, 8) == -ENOMEM);
		assert(!has_move_slot(&other));
		/* The map's reservation stays until the task is reaped. */
		other.__state = 0;
		other.exit_state = EXIT_ZOMBIE;
		resctrl_compat_probe_free(NULL, &other);
		assert(!has_slot(&other));
	} else if (!strcmp(argv[1], "reaped-while-reserving-a-move-record")) {
		other.__state = TASK_NEW;
		reserve_hook = wake_and_reap;
		reserve_hook_xa = &resctrl_compat_new_task_moves;
		assert(!resctrl_compat_task_reserve(&other));
		assert(!reserve_hook && !has_slot(&other) && !has_move_slot(&other));
	} else if (!strcmp(argv[1], "the-free-probe-skips-an-empty-record-array")) {
		resctrl_compat_task_set(&task, 3, 7);
		task.exit_state = EXIT_ZOMBIE;
		locks = 0;
		resctrl_compat_probe_free(NULL, &task);
		assert(locks == 1 && !has_slot(&task));
	} else if (!strcmp(argv[1], "the-free-probe-locks-the-records-only-for-its-own")) {
		/* other's record keeps the array non-empty while task is reaped. */
		other.__state = TASK_NEW;
		assert(!tasks_write(&other, 4, 8));
		task.exit_state = EXIT_ZOMBIE;
		locks = 0;
		resctrl_compat_probe_free(NULL, &task);
		/* Only the task map's erase locks. */
		assert(locks == 1 && has_move_slot(&other));
		/* A reservation alone is still erased with its task. */
		task.exit_state = 0;
		task.__state = TASK_NEW;
		assert(!resctrl_compat_task_reserve(&task) && has_move_slot(&task));
		task.__state = 0;
		task.exit_state = EXIT_ZOMBIE;
		locks = 0;
		resctrl_compat_probe_free(NULL, &task);
		assert(locks == 2 && !has_slot(&task) && !has_move_slot(&task));
		assert(has_move_slot(&other) && closid_of(&other) == 4);
		assert(!rcu_depth);
	} else {
		fprintf(stderr, "unknown case %s\n", argv[1]);
		return 2;
	}
	assert(!resctrl_compat_task_ids.locked && !irqs_off);
	assert(!resctrl_compat_new_task_moves.locked);
	return 0;
}
