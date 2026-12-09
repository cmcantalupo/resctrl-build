#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""The tasks write's skip test of patch 0009 against task_newtask and the wake.

Compiles the condition that patch 0009 adds to __rdtgroup_move_task(), with
mocks in which the task_newtask probe copies the parent's IDs and the child is
woken right after the first of its two checks reads the task. A write of a new
child into a group it seems to be in must still set the group. Not a
concurrency test: the interleaving is forced.
"""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
PATCH = ROOT / "patches/0009-rdtgroup-keep-move-of-new-task.patch"

HARNESS = r"""
#include <assert.h>
#include <stdbool.h>

#define TASK_NEW 0x0800
struct task_struct { unsigned int state, closid, rmid; };
struct rdtgroup { unsigned int closid, rmid; };
static const struct task_struct parent = { 0, 3, 7 };
static int checks;

/* Another CPU fires task_newtask (no move recorded yet) and wakes the child. */
static void after_check(struct task_struct *t)
{
    if (checks++ || t->state != TASK_NEW)
        return;
    t->closid = parent.closid;
    t->rmid = parent.rmid;
    t->state = 0;
}

static bool task_in_rdtgroup(struct task_struct *t, struct rdtgroup *g)
{
    bool in = t->closid == g->closid && t->rmid == g->rmid;

    after_check(t);
    return in;
}

static bool is_new(struct task_struct *t)
{
    bool new_task = t->state == TASK_NEW;

    after_check(t);
    return new_task;
}
#define resctrl_compat_task_is_new(t) is_new(t)

static int move(struct task_struct *tsk, struct rdtgroup *rdtgrp)
{
CONDITION
        return 0;
    tsk->closid = rdtgrp->closid;
    tsk->rmid = rdtgrp->rmid;
    return 0;
}

static void write_case(unsigned int state, struct rdtgroup group)
{
    struct task_struct child = { state, 0, 0 };

    checks = 0;
    move(&child, &group);
    assert(child.closid == group.closid && child.rmid == group.rmid);
}

int main(void)
{
    /* The new child seems to be in the default group until the probe runs. */
    write_case(TASK_NEW, (struct rdtgroup){ 0, 0 });
    write_case(TASK_NEW, (struct rdtgroup){ 1, 2 });
    write_case(TASK_NEW, (struct rdtgroup){ 3, 7 });
    /* A woken task already in the group is skipped. */
    write_case(0, (struct rdtgroup){ 0, 0 });
    return 0;
}
"""


class TasksWriteNewTaskTests(unittest.TestCase):
    def test_a_write_racing_task_newtask_and_the_wake_sets_the_group(self):
        conditions = [line[1:] for line in PATCH.read_text().splitlines()
                      if line.startswith("+\tif (") and "resctrl_compat_task_is_new" in line]
        self.assertEqual(len(conditions), 1, conditions)
        with tempfile.TemporaryDirectory() as directory:
            binary = str(Path(directory) / "tasks_write")
            result = subprocess.run(
                [*shlex.split(os.environ.get("CC", "cc")), "-std=gnu11", "-Wall", "-Wextra",
                 "-Werror", "-x", "c", "-", "-o", binary],
                input=HARNESS.replace("CONDITION", conditions[0]), text=True,
                capture_output=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            result = subprocess.run([binary], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
