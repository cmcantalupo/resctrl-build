#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""The task_newtask probe of compat/sched.c with the kernel's task fields.

Compiled against mocked locks: a child outside the default group gets its
parent's IDs unless a tasks write moved it, and a child in the default group,
a fork's copy or a tasks write's move, is left there without taking the lock.
Not a concurrency test.
"""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]

MOCKS = r"""
#include <assert.h>
#include <stdint.h>

typedef uint32_t u32;
#define RESCTRL_COMPAT_USE_TASK_FIELDS
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) ((x) = (v))
#define resctrl_compat_task_set(t, c, r) \
    do { WRITE_ONCE((t)->closid, (c)); WRITE_ONCE((t)->rmid, (r)); } while (0)
struct task_struct { u32 closid, rmid; };
static int tasklist_lock, locks, held;
#define write_lock_irq(lock) (assert(!held), held = 1, locks++, (void)(lock))
#define write_unlock_irq(lock) (assert(held), held = 0, (void)(lock))
static struct task_struct *current;
/* The move records of compat/sched.c, tested by test_task_map.py. */
static int moved, erased;
static int resctrl_compat_new_task_moved(struct task_struct *t) { return assert(held), moved; }
static int resctrl_compat_new_task_reserve(struct task_struct *t) { return 0; }
static void resctrl_compat_new_task_erase(struct task_struct *t) { erased++; }
"""

MAIN = r"""
static void fork_case(u32 parent_closid, u32 parent_rmid, u32 child_closid, u32 child_rmid,
                      u32 closid, u32 rmid)
{
    struct task_struct parent = { parent_closid, parent_rmid };
    struct task_struct child = { child_closid, child_rmid };

    current = &parent;
    resctrl_compat_probe_newtask(0, &child, 0);
    assert(child.closid == closid && child.rmid == rmid && !held);
}

int main(void)
{
    fork_case(0, 0, 0, 0, 0, 0);
    /* A tasks write moved the new child into the default group: kept. */
    fork_case(3, 7, 0, 0, 0, 0);
    assert(locks == 0);
    /* A group walk moved the parent after dup_task_struct() copied it. */
    fork_case(0, 0, 3, 7, 0, 0);
    fork_case(4, 8, 3, 7, 4, 8);
    assert(locks == 2);
    /* A tasks write moved the new child before task_newtask: kept. */
    moved = 1;
    fork_case(4, 8, 3, 7, 3, 7);
    assert(locks == 3);
    assert(!resctrl_compat_task_reserve(&(struct task_struct){ 0, 0 }));
    resctrl_compat_probe_free(0, &(struct task_struct){ 0, 0 });
    assert(erased == 1);
    return 0;
}
"""


class NativeForkTests(unittest.TestCase):
    def test_child_in_the_default_group_or_moved_is_left_there(self):
        source = (ROOT / "compat/sched.c").read_text()
        block = source[source.index("#ifdef RESCTRL_COMPAT_USE_TASK_FIELDS\n/*"):
                       source.index("/* None of these tracepoints are exported. */")]
        with tempfile.TemporaryDirectory() as directory:
            binary = str(Path(directory) / "native_fork")
            result = subprocess.run(
                [*shlex.split(os.environ.get("CC", "cc")), "-std=gnu11", "-Wall", "-Wextra",
                 "-Werror", "-Wno-unused-parameter", "-x", "c", "-", "-o", binary],
                input=MOCKS + block + MAIN, text=True, capture_output=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            result = subprocess.run([binary], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
