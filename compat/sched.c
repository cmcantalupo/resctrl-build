// SPDX-License-Identifier: GPL-2.0
/*
 * Context-switch hook, and the per-task CLOSID/RMID store for kernels
 * without task_struct::closid/rmid (or with RESCTRL_COMPAT_FORCE_TASK_MAP).
 */
#undef pr_fmt
#define pr_fmt(fmt) KBUILD_MODNAME ": " fmt

#include <linux/sched.h>
#include <linux/sched/task.h>
#include <linux/string.h>
#include <linux/tracepoint.h>
#include <linux/xarray.h>
#include <trace/events/sched.h>
#include <trace/events/task.h>
#include <resctrl_compat/asm/resctrl.h>

static struct tracepoint *resctrl_compat_tp_switch, *resctrl_compat_tp_newtask,
			 *resctrl_compat_tp_exit, *resctrl_compat_tp_free;

/* Before __switch_to(), where a built-in resctrl would write the MSR. */
static void notrace resctrl_compat_probe_switch(void *data, bool preempt,
						struct task_struct *prev,
#ifdef RESCTRL_COMPAT_HAVE_SCHED_SWITCH_PREV_STATE
						struct task_struct *next,
						unsigned int prev_state)
#else
						struct task_struct *next)
#endif
{
	resctrl_arch_sched_in(next);
}

/*
 * copy_process() makes a new task visible (its PID, the fork event,
 * cgroup.procs) before it fires task_newtask, so a tasks write can move it
 * first. Such a move is recorded here, so that the probe keeps it instead of
 * copying the parent's IDs over it. A record lives until the task is reaped.
 */
static DEFINE_XARRAY_FLAGS(resctrl_compat_new_task_moves, XA_FLAGS_LOCK_IRQ);

static int resctrl_compat_new_task_reserve(struct task_struct *t)
{
	int ret;

	if (!resctrl_compat_task_is_new(t))
		return 0;
	ret = xa_reserve_irq(&resctrl_compat_new_task_moves, (unsigned long)t, GFP_KERNEL);
	/* It may sleep, and the task run and be reaped meanwhile. */
	smp_mb();
	if (!ret && READ_ONCE(t->exit_state))
		xa_cmpxchg_irq(&resctrl_compat_new_task_moves, (unsigned long)t,
			       XA_ZERO_ENTRY, NULL, 0);
	return ret;
}

/* A tasks write set t's IDs; the caller holds tasklist_lock for read. */
void resctrl_compat_task_moved(struct task_struct *t)
{
	unsigned long flags;

	/* wake_up_new_task() runs after task_newtask: the probe is done. */
	if (!resctrl_compat_task_is_new(t))
		return;
	xa_lock_irqsave(&resctrl_compat_new_task_moves, flags);
	/* resctrl_compat_task_reserve() reserved the slot: no allocation. */
	__xa_store(&resctrl_compat_new_task_moves, (unsigned long)t, xa_mk_value(1),
		   GFP_ATOMIC);
	xa_unlock_irqrestore(&resctrl_compat_new_task_moves, flags);
}

/* Under tasklist_lock for write: a move has been recorded, or is yet to set the IDs. */
static bool resctrl_compat_new_task_moved(struct task_struct *t)
{
	return xa_load(&resctrl_compat_new_task_moves, (unsigned long)t);
}

static void resctrl_compat_new_task_erase(struct task_struct *t)
{
	XA_STATE(xas, &resctrl_compat_new_task_moves, (unsigned long)t);
	unsigned long flags;
	void *entry;

	/* Records are rare, and none is added for a task that can be reaped. */
	if (xa_empty(&resctrl_compat_new_task_moves))
		return;
	/* Lock only for t's own slot; unlike xa_load(), xas_load() sees a reservation. */
	rcu_read_lock();
	entry = xas_load(&xas);
	rcu_read_unlock();
	if (!entry)
		return;
	xa_lock_irqsave(&resctrl_compat_new_task_moves, flags);
	__xa_erase(&resctrl_compat_new_task_moves, (unsigned long)t);
	xa_unlock_irqrestore(&resctrl_compat_new_task_moves, flags);
}

#ifndef RESCTRL_COMPAT_USE_TASK_FIELDS
/* Task address -> (closid << 32) | rmid; no entry means the default group. */
static DEFINE_XARRAY_FLAGS(resctrl_compat_task_ids, XA_FLAGS_LOCK_IRQ);

/* IRQ-safe: probe_free() runs in softirq, and task_fork() under write_lock_irq(). */
static int resctrl_compat_task_ids_store(struct task_struct *t, unsigned long ids)
{
	unsigned long flags;
	void *old;

	xa_lock_irqsave(&resctrl_compat_task_ids, flags);
	/* Only GFP_ATOMIC: a blocking allocation would enable interrupts to sleep. */
	old = __xa_store(&resctrl_compat_task_ids, (unsigned long)t, xa_mk_value(ids),
			 GFP_ATOMIC);
	xa_unlock_irqrestore(&resctrl_compat_task_ids, flags);
	return xa_err(old);
}

static void resctrl_compat_task_ids_erase(struct task_struct *t)
{
	unsigned long flags;

	xa_lock_irqsave(&resctrl_compat_task_ids, flags);
	__xa_erase(&resctrl_compat_task_ids, (unsigned long)t);
	xa_unlock_irqrestore(&resctrl_compat_task_ids, flags);
}

static unsigned long resctrl_compat_task_entry(struct task_struct *t)
{
	/* Non-leader exec changes the TID, not the task object. */
	void *entry = xa_load(&resctrl_compat_task_ids, (unsigned long)t);

	return entry ? xa_to_value(entry) : 0;
}

u32 resctrl_compat_task_closid(struct task_struct *t)
{
	return resctrl_compat_task_entry(t) >> 32;
}

u32 resctrl_compat_task_rmid(struct task_struct *t)
{
	return (u32)resctrl_compat_task_entry(t);
}

void resctrl_compat_task_get_ids(struct task_struct *t, u32 *closid, u32 *rmid)
{
	unsigned long ids = resctrl_compat_task_entry(t);

	*closid = ids >> 32;
	*rmid = (u32)ids;
}

/*
 * Reserve the task's slot where the caller may sleep, so that the later
 * resctrl_compat_task_set() of a task that has no entry yet cannot fail for
 * lack of memory. A reservation reads as "no entry" and is erased with the
 * task. A task that already is a zombie is never recorded: nothing to reserve.
 */
int resctrl_compat_task_reserve(struct task_struct *t)
{
	int ret;

	if (READ_ONCE(t->exit_state))
		return 0;
	ret = xa_reserve_irq(&resctrl_compat_task_ids, (unsigned long)t, GFP_KERNEL);
	/* It may sleep, and the task be reaped meanwhile: release only the reservation. */
	smp_mb();
	if (!ret && READ_ONCE(t->exit_state))
		xa_cmpxchg_irq(&resctrl_compat_task_ids, (unsigned long)t,
			       XA_ZERO_ENTRY, NULL, 0);
	if (ret)
		return ret;
	return resctrl_compat_new_task_reserve(t);
}

/*
 * Callers keep t alive through a task reference, RCU or a tracepoint callback.
 * The map holds scalar IDs, not a task reference; this setter cannot sleep.
 *
 * Native task fields live until the task is freed. The map has to give the
 * same lifetime without a final-free hook: probe_free() erases the entry when
 * the task is reaped, and a setter must not leave one behind after that.
 */
void resctrl_compat_task_set(struct task_struct *t, u32 closid, u32 rmid)
{
	unsigned long ids = (unsigned long)closid << 32 | rmid;

	/* A zombie never runs again, and its address is about to be reused. */
	if (!ids || READ_ONCE(t->exit_state)) {
		resctrl_compat_task_ids_erase(t);
		return;
	}
	if (resctrl_compat_task_ids_store(t, ids)) {
		pr_warn_ratelimited("no memory to record the group of task %d\n", t->pid);
		return;
	}
	/*
	 * The task may have become a zombie, and been reaped and its entry
	 * erased, between the check above and the store. exit_state is set
	 * before the free probe runs, so if the free probe's erase came before
	 * our store this sees it, and if not, the probe erases our entry.
	 */
	smp_mb();
	if (READ_ONCE(t->exit_state))
		resctrl_compat_task_ids_erase(t);
}

/* What dup_task_struct() does for the task fields, stale entries included. */
static void resctrl_compat_task_fork(struct task_struct *parent,
				     struct task_struct *child)
{
	unsigned long ids;

	/* Default group, and no entry left from an earlier task at this address. */
	if (!resctrl_compat_task_entry(parent) && !resctrl_compat_task_entry(child))
		return;
	/*
	 * Exclude rdt_move_group_tasks(), as in the task-field variant: the
	 * child is on the list but has no entry until here.
	 */
	write_lock_irq(&tasklist_lock);
	if (!resctrl_compat_new_task_moved(child)) {
		ids = resctrl_compat_task_entry(parent);
		if (ids)
			resctrl_compat_task_set(child, ids >> 32, (u32)ids);
		else if (resctrl_compat_task_entry(child))
			/* The child's address was reused: it starts in the default group. */
			resctrl_compat_task_set(child, 0, 0);
	}
	write_unlock_irq(&tasklist_lock);
}

/*
 * The task stops running soon: its group no longer matters. Late setters are
 * handled by resctrl_compat_task_set() and probe_free() below.
 */
static void resctrl_compat_probe_exit(void *data, struct task_struct *t
#ifdef RESCTRL_COMPAT_HAVE_SCHED_EXIT_GROUP_DEAD
				  , bool group_dead
#endif
				  )
{
	resctrl_compat_task_set(t, 0, 0);
}

/*
 * The task was reaped: the last erase before its address can be reused. A
 * setter that still holds a reference sees exit_state and records nothing.
 */
static void resctrl_compat_probe_free(void *data, struct task_struct *t)
{
	resctrl_compat_task_ids_erase(t);
	resctrl_compat_new_task_erase(t);
}
#endif

#ifdef RESCTRL_COMPAT_USE_TASK_FIELDS
/*
 * dup_task_struct() copies closid/rmid before the child joins the task list,
 * without any lock the module can take. A child that joins after
 * rdt_move_group_tasks() has walked the list keeps the removed group's IDs.
 *
 * The task_newtask probe calls this in copy_process(), after it linked the
 * child and before anyone wakes it, so the child has not run yet. It copies
 * the parent's IDs again, holding the module's tasklist_lock (compat/stubs.c)
 * for write. rdt_move_group_tasks() holds it for read, so the copy runs wholly
 * before the walk (the child is on the list: the walk moves it) or wholly
 * after it (the parent was moved: the copy takes the new IDs). The
 * tasks-file move holds it for read too, so the two fields are never torn,
 * and records the move of a new task, which the copy then keeps.
 */
static void resctrl_compat_task_fork(struct task_struct *parent,
				     struct task_struct *child)
{
	u32 closid, rmid;

	/* The default group is never removed: its IDs cannot go stale. */
	if (!READ_ONCE(child->closid) && !READ_ONCE(child->rmid))
		return;
	write_lock_irq(&tasklist_lock);
	if (!resctrl_compat_new_task_moved(child)) {
		closid = READ_ONCE(parent->closid);
		rmid = READ_ONCE(parent->rmid);
		resctrl_compat_task_set(child, closid, rmid);
	}
	write_unlock_irq(&tasklist_lock);
}

/* The task fields need no memory; a new task's move record may. */
int resctrl_compat_task_reserve(struct task_struct *t)
{
	return resctrl_compat_new_task_reserve(t);
}

/* The task was reaped: the last erase before its address can be reused. */
static void resctrl_compat_probe_free(void *data, struct task_struct *t)
{
	resctrl_compat_new_task_erase(t);
}
#endif

/*
 * copy_process() fires task_newtask for every task it creates, linked and not
 * yet woken: forks, and also the io_uring and vhost workers, which never reach
 * sched_process_fork. The new task is always a copy of current.
 */
static void resctrl_compat_probe_newtask(void *data, struct task_struct *child,
#ifdef RESCTRL_COMPAT_HAVE_TASK_NEWTASK_U64
					 u64 clone_flags)
#else
					 unsigned long clone_flags)
#endif
{
	resctrl_compat_task_fork(current, child);
}

/* None of these tracepoints are exported. */
static void resctrl_compat_find_tracepoint(struct tracepoint *tp, void *priv)
{
	if (!strcmp(tp->name, "sched_switch"))
		resctrl_compat_tp_switch = tp;
	else if (!strcmp(tp->name, "task_newtask"))
		resctrl_compat_tp_newtask = tp;
	else if (!strcmp(tp->name, "sched_process_exit"))
		resctrl_compat_tp_exit = tp;
	else if (!strcmp(tp->name, "sched_process_free"))
		resctrl_compat_tp_free = tp;
}

int resctrl_compat_sched_init(void)
{
	int ret;

	check_trace_callback_type_sched_switch(resctrl_compat_probe_switch);
	for_each_kernel_tracepoint(resctrl_compat_find_tracepoint, NULL);
	if (!resctrl_compat_tp_switch || !resctrl_compat_tp_newtask || !resctrl_compat_tp_exit ||
	    !resctrl_compat_tp_free)
		return -ENOENT;

	ret = tracepoint_probe_register(resctrl_compat_tp_switch,
					(void *)resctrl_compat_probe_switch, NULL);
	if (ret)
		return ret;
	check_trace_callback_type_task_newtask(resctrl_compat_probe_newtask);
	check_trace_callback_type_sched_process_free(resctrl_compat_probe_free);
	ret = tracepoint_probe_register(resctrl_compat_tp_newtask,
					(void *)resctrl_compat_probe_newtask, NULL);
	if (ret)
		goto err_switch;
#ifndef RESCTRL_COMPAT_USE_TASK_FIELDS
	check_trace_callback_type_sched_process_exit(resctrl_compat_probe_exit);
	ret = tracepoint_probe_register(resctrl_compat_tp_exit,
					(void *)resctrl_compat_probe_exit, NULL);
	if (ret)
		goto err_newtask;
#endif
	ret = tracepoint_probe_register(resctrl_compat_tp_free,
					(void *)resctrl_compat_probe_free, NULL);
	if (ret)
		goto err_exit;
	return 0;

err_exit:
#ifndef RESCTRL_COMPAT_USE_TASK_FIELDS
	tracepoint_probe_unregister(resctrl_compat_tp_exit,
				    (void *)resctrl_compat_probe_exit, NULL);
err_newtask:
#endif
	tracepoint_probe_unregister(resctrl_compat_tp_newtask,
				    (void *)resctrl_compat_probe_newtask, NULL);
err_switch:
	tracepoint_probe_unregister(resctrl_compat_tp_switch,
				    (void *)resctrl_compat_probe_switch, NULL);
	tracepoint_synchronize_unregister();
	/* Mirror normal teardown after all possible writers have drained. */
#ifndef RESCTRL_COMPAT_USE_TASK_FIELDS
	xa_destroy(&resctrl_compat_task_ids);
#endif
	xa_destroy(&resctrl_compat_new_task_moves);
	return ret;
}

void resctrl_compat_sched_exit(void)
{
	tracepoint_probe_unregister(resctrl_compat_tp_free,
				    (void *)resctrl_compat_probe_free, NULL);
#ifndef RESCTRL_COMPAT_USE_TASK_FIELDS
	tracepoint_probe_unregister(resctrl_compat_tp_exit,
				    (void *)resctrl_compat_probe_exit, NULL);
#endif
	tracepoint_probe_unregister(resctrl_compat_tp_newtask,
				    (void *)resctrl_compat_probe_newtask, NULL);
	tracepoint_probe_unregister(resctrl_compat_tp_switch,
				    (void *)resctrl_compat_probe_switch, NULL);
	tracepoint_synchronize_unregister();
#ifndef RESCTRL_COMPAT_USE_TASK_FIELDS
	xa_destroy(&resctrl_compat_task_ids);
#endif
	xa_destroy(&resctrl_compat_new_task_moves);
}
