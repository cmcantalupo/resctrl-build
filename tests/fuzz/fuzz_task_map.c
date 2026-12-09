// SPDX-License-Identifier: GPL-2.0
/*
 * libFuzzer target for the XArray task map of compat/sched.c: the setter,
 * reserve, the new-task, exit and free probes, and the records of tasks
 * writes that move a new task, against a mocked XArray.
 *
 * The input is a sequence of operations on eight task addresses: set,
 * reserve, fork, exit, become a zombie, be reaped, allocation failures, and
 * the two interleavings the setter must survive (reaped, or a zombie, at the
 * store). A fork also runs in stages, as copy_process() makes the child
 * visible before task_newtask: link the child, fire task_newtask, wake it.
 * A tasks write (reserve, then set and record) can come at any stage, and a
 * reservation can be interrupted by the task running and being reaped. The
 * harness keeps a model of the map and the move records and checks after
 * every operation that the code agrees with it: no entry or record for a
 * reaped address, a reservation makes the later store allocation-free, a fork
 * copies the parent's IDs unless a tasks write moved the child first, and the
 * locks are released with interrupts restored. The mocks offer only the
 * IRQ-safe XArray calls and check that each store and erase holds the lock
 * with interrupts off. At the end it reaps every task and checks that both
 * arrays are empty. It tests the map's lifetime rules, not the kernel's
 * XArray or real concurrency.
 *
 * Input layout: records of three bytes, (operation, a, b). The task is
 * a % 8; for a fork or a link, a % 8 is the parent and b % 8 the child. The
 * IDs are closid (b >> 3) & 3 and rmid b & 7, so both are often 0.
 */
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint32_t u32;
typedef unsigned int gfp_t;

#define CHECK(expr) do { \
	if (!(expr)) { \
		fprintf(stderr, "%s:%d: %s\n", __FILE__, __LINE__, #expr); \
		abort(); \
	} \
} while (0)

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

/* A small XArray: a key holds a value, a reservation (reads as empty), or nothing. */
enum { TASKS = 8, SLOTS = 2 * TASKS };
#define XA_ZERO ((void *)0x2)
#define XA_FLAGS_LOCK_IRQ 1u
struct xa_slot {
	unsigned long key;
	void *val;
	bool used;
};
struct xarray {
	struct xa_slot slot[SLOTS];
	bool fail_atomic, fail_kernel;
	bool locked;
};
/* Only the IRQ-safe calls are mocked, as in tests/unit/task_map_harness.c. */
#define DEFINE_XARRAY_FLAGS(name, flags) struct xarray name; \
	_Static_assert((flags) == XA_FLAGS_LOCK_IRQ, "the map's lock is taken in softirq")
#define xa_mk_value(v) ((void *)(((unsigned long)(v) << 1) | 1))
#define xa_to_value(e) ((unsigned long)(e) >> 1)

/* This CPU's interrupts; the free probe takes the map's lock in softirq. */
static bool irqs_off;
/* Runs as the next lock is taken: another CPU's critical section came first. */
static void (*lock_hook)(void);
static struct task_struct *hook_task;

static unsigned long mock_lock_irqsave(struct xarray *xa)
{
	unsigned long flags = irqs_off;

	if (lock_hook) {
		void (*hook)(void) = lock_hook;

		lock_hook = NULL;
		hook();
	}
	CHECK(!xa->locked);
	xa->locked = true;
	irqs_off = true;
	return flags;
}

static void mock_unlock_irqrestore(struct xarray *xa, unsigned long flags)
{
	CHECK(xa->locked && irqs_off);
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

static struct xa_slot *xa_find(struct xarray *xa, unsigned long key)
{
	for (size_t i = 0; i < SLOTS; i++)
		if (xa->slot[i].used && xa->slot[i].key == key)
			return &xa->slot[i];
	return NULL;
}

static struct xa_slot *xa_insert(struct xarray *xa, unsigned long key)
{
	for (size_t i = 0; i < SLOTS; i++) {
		if (!xa->slot[i].used) {
			xa->slot[i] = (struct xa_slot){ .key = key, .used = true };
			return &xa->slot[i];
		}
	}
	/* More entries than tasks: something outlived its task. */
	CHECK(!"mock xarray full");
	return NULL;
}

static void *xa_load(struct xarray *xa, unsigned long key)
{
	struct xa_slot *slot = xa_find(xa, key);

	return slot && slot->val != XA_ZERO ? slot->val : NULL;
}

static int rcu_depth;
#define rcu_read_lock() (rcu_depth++)
static void rcu_read_unlock(void)
{
	CHECK(rcu_depth > 0);
	rcu_depth--;
}
struct xa_state { struct xarray *xa; unsigned long index; };
#define XA_STATE(name, array, index) struct xa_state name = { array, index }

/* The lockless lookup: a reservation reads as XA_ZERO_ENTRY, not as empty. */
static void *xas_load(struct xa_state *xas)
{
	struct xa_slot *slot = xa_find(xas->xa, xas->index);

	CHECK(rcu_depth > 0);
	return slot ? slot->val : NULL;
}

static bool xa_empty(struct xarray *xa)
{
	for (size_t i = 0; i < SLOTS; i++)
		if (xa->slot[i].used)
			return false;
	return true;
}

static void *__xa_store(struct xarray *xa, unsigned long key, void *entry, gfp_t gfp)
{
	struct xa_slot *slot;

	/* Under the lock with interrupts off, an allocation must not sleep. */
	CHECK(xa->locked && irqs_off && gfp == GFP_ATOMIC);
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
	struct xa_slot *slot = xa_find(xa, key);
	void *old;

	CHECK(xa->locked && irqs_off);
	if (!slot)
		return NULL;
	old = slot->val == XA_ZERO ? NULL : slot->val;
	slot->used = false;
	return old;
}

/* Takes the lock with xa_lock_irq() and may sleep: interrupts must be on. */
static void (*reserve_hook)(void);
/* The array whose reservation runs the hook, while its allocation sleeps. */
static struct xarray *reserve_hook_xa;
static int xa_reserve_irq(struct xarray *xa, unsigned long key, gfp_t gfp)
{
	CHECK(!xa->locked && !irqs_off && gfp == GFP_KERNEL);
	if (reserve_hook && reserve_hook_xa == xa) {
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

#define XA_ZERO_ENTRY XA_ZERO
static void *xa_cmpxchg_irq(struct xarray *xa, unsigned long key, void *old, void *entry,
			    gfp_t gfp)
{
	__typeof__(xa->slot[0]) *slot = xa_find(xa, key);
	void *curr = slot ? slot->val : NULL;

	CHECK(!xa->locked && !irqs_off && !gfp && old == XA_ZERO && !entry);
	if (slot && curr == old)
		slot->used = false;
	return curr == XA_ZERO ? NULL : curr;
}

/* The map code of compat/sched.c, between its markers, unmodified. */
/* The fork probe excludes the walk with the module's tasklist_lock; no threads here. */
static int tasklist_lock;
#define write_lock_irq(lock) do { CHECK(!irqs_off); irqs_off = true; (void)(lock); } while (0)
#define write_unlock_irq(lock) do { CHECK(irqs_off); irqs_off = false; (void)(lock); } while (0)
/* copy_process() duplicates current; the new-task probe reads it. */
static struct task_struct *current;
#include "task_map.c"

static struct task_struct tasks[TASKS];
static struct {
	unsigned long ids;	/* (closid << 32) | rmid; 0: no value */
	bool reserved;		/* a slot that reads as no value */
	bool live;		/* the address holds a task that is not reaped */
	bool moved;		/* a tasks write's record of a move before task_newtask */
	bool move_reserved;	/* a record slot that reads as no record */
	bool pending;		/* linked, and task_newtask has not fired */
	bool forking;		/* in copy_process() for a pending child */
	int parent;		/* the creator of a pending child */
} model[TASKS];
/* Moves that task_newtask kept: the seeds must reach that path. */
static unsigned int kept;

enum { OP_SET, OP_SET_REAPED_AT_STORE, OP_SET_ZOMBIE_AT_STORE, OP_RESERVE, OP_FORK,
	OP_EXIT, OP_ZOMBIE, OP_FREE, OP_FAIL_ATOMIC, OP_FAIL_KERNEL, OP_LINK, OP_NEWTASK,
	OP_WAKE, OP_TASKS_WRITE, OP_RESERVE_REAPED, OPS };

static int index_of(struct task_struct *t)
{
	return (int)(t - tasks);
}

static bool has_slot(int i)
{
	return xa_find(&resctrl_compat_task_ids, (unsigned long)&tasks[i]);
}

static bool has_move_slot(int i)
{
	return xa_find(&resctrl_compat_new_task_moves, (unsigned long)&tasks[i]);
}

/* A task that has run, and is not creating one: it can exit and fork. */
static bool running(int i)
{
	return model[i].live && !model[i].forking && tasks[i].__state != TASK_NEW;
}

/* The model of resctrl_compat_task_set(), without interleavings. */
static void model_set(int i, unsigned long ids)
{
	if (!ids || tasks[i].exit_state) {
		model[i].ids = 0;
		model[i].reserved = false;
	} else if (model[i].ids || model[i].reserved ||
		   !resctrl_compat_task_ids.fail_atomic) {
		model[i].ids = ids;
		model[i].reserved = false;
	}
}

/* The task becomes a zombie and is reaped between the setter's check and its store. */
static void reap_at_store(void)
{
	struct task_struct *t = hook_task;

	t->exit_state = EXIT_ZOMBIE;
	resctrl_compat_probe_free(NULL, t);
	model[index_of(t)].live = false;
	model[index_of(t)].moved = false;
	model[index_of(t)].move_reserved = false;
}

/* The task becomes a zombie at the store, before the setter's second check. */
static void zombie_at_store(void)
{
	hook_task->exit_state = EXIT_ZOMBIE;
}

/* The model of resctrl_compat_task_reserve(): its result, and the slots it adds. */
static int model_reserve(int i)
{
	if (tasks[i].exit_state)
		return 0;
	if (!model[i].ids && !model[i].reserved) {
		if (resctrl_compat_task_ids.fail_kernel)
			return -ENOMEM;
		model[i].reserved = true;
	}
	if (tasks[i].__state != TASK_NEW || model[i].moved || model[i].move_reserved)
		return 0;
	if (resctrl_compat_new_task_moves.fail_kernel)
		return -ENOMEM;
	model[i].move_reserved = true;
	return 0;
}

/* task_newtask fires for a pending child: it keeps a recorded move. */
static void newtask(int c)
{
	int p = model[c].parent;

	current = &tasks[p];
	resctrl_compat_probe_newtask(NULL, &tasks[c], 0);
	current = NULL;
	if (model[c].moved)
		kept++;
	else if (model[p].ids)
		model_set(c, model[p].ids);
	else if (model[c].ids)
		model_set(c, 0);
	model[c].pending = false;
	model[p].forking = false;
}

/* rdtgroup_move_task(): reserve, then set and record, as patches 0006, 0008 and 0009 do. */
static void tasks_write(int i, unsigned long ids)
{
	struct task_struct *t = &tasks[i];
	int expected = model_reserve(i);

	CHECK(resctrl_compat_task_reserve(t) == expected);
	if (expected)
		return;
	/* Already in the group: nothing to do, unless the task is new. */
	if (model[i].ids == ids && t->__state != TASK_NEW)
		return;
	resctrl_compat_task_set(t, ids >> 32, (u32)ids);
	resctrl_compat_task_moved(t);
	model_set(i, ids);
	if (t->__state == TASK_NEW) {
		model[i].moved = true;
		model[i].move_reserved = false;
	}
}

/* The task runs, exits and is reaped while a reservation sleeps. */
static void reap_while_reserving(void)
{
	struct task_struct *t = hook_task;
	int i = index_of(t);

	if (model[i].pending)
		newtask(i);
	t->__state = 0;
	resctrl_compat_probe_exit(NULL, t, false);
	t->exit_state = EXIT_ZOMBIE;
	resctrl_compat_probe_free(NULL, t);
	model[i] = (__typeof__(model[i])){ 0 };
}

static void check_model(void)
{
	int used = 0, expected = 0, moves_used = 0, moves_expected = 0;

	for (int i = 0; i < TASKS; i++) {
		unsigned int closid, rmid;
		unsigned long ids = model[i].ids;

		/* A reaped address holds nothing until a new task gets it. */
		if (!model[i].live)
			CHECK(!ids && !model[i].reserved && !model[i].moved &&
			      !model[i].move_reserved);
		resctrl_compat_task_get_ids(&tasks[i], &closid, &rmid);
		CHECK(closid == ids >> 32 && rmid == (u32)ids);
		CHECK(resctrl_compat_task_closid(&tasks[i]) == closid);
		CHECK(resctrl_compat_task_rmid(&tasks[i]) == rmid);
		CHECK(has_slot(i) == (ids || model[i].reserved));
		expected += ids || model[i].reserved;
		CHECK(resctrl_compat_new_task_moved(&tasks[i]) == model[i].moved);
		CHECK(has_move_slot(i) == (model[i].moved || model[i].move_reserved));
		moves_expected += model[i].moved || model[i].move_reserved;
	}
	for (int i = 0; i < SLOTS; i++) {
		used += resctrl_compat_task_ids.slot[i].used;
		moves_used += resctrl_compat_new_task_moves.slot[i].used;
	}
	CHECK(used == expected && moves_used == moves_expected);
}

static void step(uint8_t op, uint8_t a, uint8_t b)
{
	int i = a % TASKS, child = b % TASKS;
	unsigned long ids = (unsigned long)((b >> 3) & 3) << 32 | (b & 7);
	struct task_struct *t = &tasks[i];
	int before = warnings, ret;

	switch (op % OPS) {
	case OP_SET: {
		bool alloc_fails = ids && !t->exit_state && !model[i].ids &&
				   !model[i].reserved && resctrl_compat_task_ids.fail_atomic;

		if (!model[i].live)
			return;
		resctrl_compat_task_set(t, ids >> 32, (u32)ids);
		model_set(i, ids);
		CHECK(warnings == before + alloc_fails);
		break;
	}
	case OP_SET_REAPED_AT_STORE:
	case OP_SET_ZOMBIE_AT_STORE:
		/* Only a store can be interleaved: a running task, and IDs to store. */
		if (!running(i) || t->exit_state || !ids)
			return;
		hook_task = t;
		lock_hook = op % OPS == OP_SET_REAPED_AT_STORE ? reap_at_store : zombie_at_store;
		resctrl_compat_task_set(t, ids >> 32, (u32)ids);
		CHECK(!lock_hook);
		model[i].ids = 0;
		model[i].reserved = false;
		break;
	case OP_RESERVE:
		if (!model[i].live)
			return;
		ret = resctrl_compat_task_reserve(t);
		CHECK(ret == model_reserve(i));
		break;
	case OP_FORK:
		/* A running parent, and a child at an address no live task holds. */
		if (!running(i) || t->exit_state || model[child].live)
			return;
		tasks[child].exit_state = 0;
		tasks[child].__state = 0;
		model[child].live = true;
		current = t;
		resctrl_compat_probe_newtask(NULL, &tasks[child], 0);
		current = NULL;
		model_set(child, model[i].ids);
		break;
	case OP_EXIT:
		if (!running(i) || t->exit_state)
			return;
		resctrl_compat_probe_exit(NULL, t, false);
		model_set(i, 0);
		break;
	case OP_ZOMBIE:
		if (running(i))
			t->exit_state = EXIT_ZOMBIE;
		break;
	case OP_FREE:
		if (!model[i].live || !t->exit_state)
			return;
		resctrl_compat_probe_free(NULL, t);
		model[i] = (__typeof__(model[i])){ 0 };
		break;
	case OP_FAIL_ATOMIC:
		/* A move record is stored into its reservation: it never allocates. */
		resctrl_compat_task_ids.fail_atomic = b & 1;
		resctrl_compat_new_task_moves.fail_atomic = b & 2;
		break;
	case OP_FAIL_KERNEL:
		resctrl_compat_task_ids.fail_kernel = b & 1;
		resctrl_compat_new_task_moves.fail_kernel = b & 2;
		break;
	case OP_LINK:
		/* copy_process() up to task_newtask: the child is visible, not yet probed. */
		if (!running(i) || t->exit_state || model[child].live)
			return;
		tasks[child].exit_state = 0;
		tasks[child].__state = TASK_NEW;
		model[child].live = true;
		model[child].pending = true;
		model[child].parent = i;
		model[i].forking = true;
		break;
	case OP_NEWTASK:
		if (model[i].pending)
			newtask(i);
		break;
	case OP_WAKE:
		if (model[i].live && !model[i].pending && t->__state == TASK_NEW)
			t->__state = 0;
		break;
	case OP_TASKS_WRITE:
		if (model[i].live)
			tasks_write(i, ids);
		break;
	case OP_RESERVE_REAPED:
		/* The task can run, exit and be reaped while the reservation sleeps. */
		if (!model[i].live || model[i].forking || t->exit_state)
			return;
		hook_task = t;
		reserve_hook = reap_while_reserving;
		reserve_hook_xa = b & 1 ? &resctrl_compat_new_task_moves : &resctrl_compat_task_ids;
		ret = resctrl_compat_task_reserve(t);
		if (reserve_hook) {
			/* The reservation never reached that array. */
			reserve_hook = NULL;
			CHECK(ret == model_reserve(i));
		} else {
			CHECK(ret == (reserve_hook_xa->fail_kernel ? -ENOMEM : 0));
		}
		break;
	}
	CHECK(!resctrl_compat_task_ids.locked && !irqs_off);
	CHECK(!resctrl_compat_new_task_moves.locked);
	CHECK(!rcu_depth);
	check_model();
}

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size);

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size)
{
	memset(&resctrl_compat_task_ids, 0, sizeof(resctrl_compat_task_ids));
	memset(&resctrl_compat_new_task_moves, 0, sizeof(resctrl_compat_new_task_moves));
	memset(tasks, 0, sizeof(tasks));
	memset(model, 0, sizeof(model));
	warnings = 0;
	kept = 0;
	lock_hook = NULL;
	reserve_hook = NULL;
	reserve_hook_xa = NULL;
	hook_task = NULL;
	irqs_off = false;
	for (int i = 0; i < TASKS; i++) {
		tasks[i].pid = 100 + i;
		/* Half the addresses start with a task, half are free for forks. */
		model[i].live = i < TASKS / 2;
	}

	for (; size >= 3; data += 3, size -= 3)
		step(data[0], data[1], data[2]);

	/* Every task exits and is reaped: nothing may stay in either array. */
	resctrl_compat_task_ids.fail_atomic = false;
	for (int i = 0; i < TASKS; i++)
		if (model[i].pending)
			newtask(i);
	for (int i = 0; i < TASKS; i++) {
		if (!model[i].live)
			continue;
		tasks[i].__state = 0;
		if (!tasks[i].exit_state)
			resctrl_compat_probe_exit(NULL, &tasks[i], false);
		tasks[i].exit_state = EXIT_ZOMBIE;
		resctrl_compat_probe_free(NULL, &tasks[i]);
		model[i] = (__typeof__(model[i])){ 0 };
	}
	check_model();
	for (int i = 0; i < SLOTS; i++)
		CHECK(!resctrl_compat_task_ids.slot[i].used &&
		      !resctrl_compat_new_task_moves.slot[i].used);
#ifdef FUZZ_REPORT
	fprintf(stderr, "ok kept=%u\n", kept);
#endif
	return 0;
}
