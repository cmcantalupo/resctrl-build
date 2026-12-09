// SPDX-License-Identifier: GPL-2.0
/* Ordered mocks for compat/sched.c, not kernel concurrency tests. */
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>

enum { SWITCH, NEWTASK, EXIT, FREE, NR_PROBES };

struct tracepoint {
	const char *name;
};

static struct tracepoint tracepoints[] = {
	{ "sched_switch" }, { "task_newtask" }, { "sched_process_exit" },
	{ "sched_process_free" },
};
static struct tracepoint *resctrl_compat_tp_switch, *resctrl_compat_tp_newtask,
			 *resctrl_compat_tp_exit, *resctrl_compat_tp_free;
static int fail_registration = -1, missing_tracepoint = -1;
static bool registered[NR_PROBES], synchronized;
static char events[32];
static size_t event_count;

/* S/N/E/R: register; s/n/e/r: unregister; |: synchronize; c: new-task write; D/M: destroy. */
static void record(char event)
{
	assert(event_count + 1 < sizeof(events));
	events[event_count++] = event;
	events[event_count] = '\0';
}

static void resctrl_compat_probe_switch(void) {}
#define check_trace_callback_type_sched_switch(probe) \
	assert((probe) == resctrl_compat_probe_switch)

/* The records of tasks writes that move a new task, in both modes. */
static struct xarray {
	unsigned int entries;
} resctrl_compat_new_task_moves;
static void resctrl_compat_probe_free(void) {}
#define check_trace_callback_type_sched_process_free(probe) \
	assert((probe) == resctrl_compat_probe_free)

#ifndef RESCTRL_COMPAT_USE_TASK_FIELDS
static struct xarray resctrl_compat_task_ids;
static bool pending_newtask;

/* Synthetic populated state: not evidence of a reachable module-init leak. */
static void resctrl_compat_probe_newtask(void)
{
	assert(!synchronized);
	resctrl_compat_task_ids.entries++;
	record('c');
}

static void resctrl_compat_probe_exit(void) {}
#define check_trace_callback_type_task_newtask(probe) \
	assert((probe) == resctrl_compat_probe_newtask)
#define check_trace_callback_type_sched_process_exit(probe) \
	assert((probe) == resctrl_compat_probe_exit)
#else
/* Native mode registers the new-task probe too: it re-copies the parent's IDs. */
static void resctrl_compat_probe_newtask(void) {}
#define check_trace_callback_type_task_newtask(probe) \
	assert((probe) == resctrl_compat_probe_newtask)
#endif

static void xa_destroy(struct xarray *xa)
{
	assert(synchronized);
	for (int i = 0; i < NR_PROBES; i++)
		assert(!registered[i]);
#ifndef RESCTRL_COMPAT_USE_TASK_FIELDS
	assert(!pending_newtask);
	if (xa == &resctrl_compat_task_ids) {
		xa->entries = 0;
		record('D');
		return;
	}
#endif
	assert(xa == &resctrl_compat_new_task_moves);
	record('M');
}

static void for_each_kernel_tracepoint(void (*visit)(struct tracepoint *, void *),
				      void *data)
{
	/* sched_process_fork misses io_uring and vhost workers: never registered. */
	struct tracepoint unrelated[] = { { "sched_process_exec" }, { "sched_process_fork" } };

	assert(!data);
	for (size_t i = 0; i < sizeof(unrelated) / sizeof(unrelated[0]); i++)
		visit(&unrelated[i], data);
	/* Deliberately enumerate in a different order from registration. */
	for (int i = NR_PROBES - 1; i >= 0; i--)
		if (i != missing_tracepoint)
			visit(&tracepoints[i], data);
}

static int probe_id(struct tracepoint *tp, void *probe, void *data)
{
	assert(!data);
	for (int i = 0; i < NR_PROBES; i++) {
		if (tp != &tracepoints[i])
			continue;
		if (i == SWITCH)
			assert(probe == (void *)resctrl_compat_probe_switch);
		else if (i == NEWTASK)
			assert(probe == (void *)resctrl_compat_probe_newtask);
#ifndef RESCTRL_COMPAT_USE_TASK_FIELDS
		else if (i == EXIT)
			assert(probe == (void *)resctrl_compat_probe_exit);
#else
		else if (i == EXIT)
			abort();
#endif
		else
			assert(probe == (void *)resctrl_compat_probe_free);
		return i;
	}
	abort();
}

static int tracepoint_probe_register(struct tracepoint *tp, void *probe, void *data)
{
	int id = probe_id(tp, probe, data);

	assert(!registered[id]);
	record("SNER"[id]);
#ifndef RESCTRL_COMPAT_USE_TASK_FIELDS
	if (id == EXIT) {
		assert(registered[NEWTASK]);
		/* Inject state while init is still trying to register exit. */
		resctrl_compat_probe_newtask();
		/* Model a callback finishing at synchronization. */
		pending_newtask = true;
	}
#endif
	if (id == fail_registration)
		return -EBUSY;
	registered[id] = true;
	return 0;
}

static int tracepoint_probe_unregister(struct tracepoint *tp, void *probe, void *data)
{
	int id = probe_id(tp, probe, data);

	assert(registered[id]);
	registered[id] = false;
	record("sner"[id]);
	return 0;
}

static void tracepoint_synchronize_unregister(void)
{
	assert(!synchronized);
	for (int i = 0; i < NR_PROBES; i++)
		assert(!registered[i]);
	record('|');
#ifndef RESCTRL_COMPAT_USE_TASK_FIELDS
	if (pending_newtask) {
		resctrl_compat_probe_newtask();
		pending_newtask = false;
	}
#endif
	synchronized = true;
}

#include "sched_helpers.c"

int main(int argc, char **argv)
{
	const struct rlimit no_core = { 0, 0 };
	const char *expected;
	int ret;

	assert(!setrlimit(RLIMIT_CORE, &no_core));
	assert(argc == 2);
	if (!strcmp(argv[1], "fail-switch"))
		fail_registration = SWITCH;
	else if (!strcmp(argv[1], "fail-newtask"))
		fail_registration = NEWTASK;
	else if (!strcmp(argv[1], "fail-exit"))
		fail_registration = EXIT;
	else if (!strcmp(argv[1], "fail-free"))
		fail_registration = FREE;
	else if (!strcmp(argv[1], "missing-switch"))
		missing_tracepoint = SWITCH;
	else if (!strcmp(argv[1], "missing-newtask"))
		missing_tracepoint = NEWTASK;
	else if (!strcmp(argv[1], "missing-exit"))
		missing_tracepoint = EXIT;
	else if (!strcmp(argv[1], "missing-free"))
		missing_tracepoint = FREE;
	else
		assert(!strcmp(argv[1], "normal"));

	ret = resctrl_compat_sched_init();
	if (missing_tracepoint >= 0) {
		assert(ret == -ENOENT);
		expected = "";
	} else if (fail_registration == SWITCH) {
		assert(ret == -EBUSY);
		expected = "S";
	} else if (fail_registration == NEWTASK) {
		assert(ret == -EBUSY);
#ifndef RESCTRL_COMPAT_USE_TASK_FIELDS
		expected = "SNs|DM";
#else
		expected = "SNs|M";
#endif
#ifndef RESCTRL_COMPAT_USE_TASK_FIELDS
	} else if (fail_registration == EXIT) {
		assert(ret == -EBUSY);
		expected = "SNEcns|cDM";
	} else if (fail_registration == FREE) {
		assert(ret == -EBUSY);
		expected = "SNEcRens|cDM";
#else
	} else if (fail_registration == FREE) {
		assert(ret == -EBUSY);
		expected = "SNRns|M";
#endif
	} else {
		assert(!ret);
		assert(registered[SWITCH]);
#ifndef RESCTRL_COMPAT_USE_TASK_FIELDS
		assert(registered[NEWTASK] && registered[EXIT] && registered[FREE]);
		assert(resctrl_compat_task_ids.entries == 1 && pending_newtask);
		expected = "SNEcRrens|cDM";
#else
		/* Native mode needs the free probe only for the move records. */
		assert(registered[NEWTASK] && !registered[EXIT] && registered[FREE]);
		expected = "SNRrns|M";
#endif
		resctrl_compat_sched_exit();
	}
	assert(!strcmp(events, expected));
	for (int i = 0; i < NR_PROBES; i++)
		assert(!registered[i]);
#ifndef RESCTRL_COMPAT_USE_TASK_FIELDS
	assert(!resctrl_compat_task_ids.entries && !pending_newtask);
#endif
	return 0;
}
