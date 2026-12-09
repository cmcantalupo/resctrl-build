#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Check the lifetime rules of the XArray task map in compat/sched.c.

Compile the real map code (setter, reserve, fork, exit and free probes, and
the records of tasks writes that move a new task) against a mocked XArray. This tests that an entry cannot outlive its task or be left
behind by a late setter, and that a reservation makes the later store free of
allocation. The mock offers only the IRQ-safe XArray calls, and checks that
every store and erase holds the map's lock with interrupts off and allocates
with GFP_ATOMIC: the free probe takes the lock in softirq. It is not a test of
the kernel's XArray or of real concurrency: the race cases force the
interleaving with a hook.
"""

import os
import pathlib
import shlex
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[2]
START = "/*\n * copy_process() makes a new task visible"
END = "/* None of these tracepoints are exported. */"


class TaskMapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory(prefix="resctrl-build-task-map-")
        cls.addClassCleanup(temporary.cleanup)
        directory = pathlib.Path(temporary.name)
        source = (ROOT / "compat/sched.c").read_text()
        (directory / "task_map.c").write_text(source[source.index(START):source.index(END)])
        cls.executable = directory / "task_map"
        harness = pathlib.Path(__file__).with_name("task_map_harness.c")
        command = [*shlex.split(os.environ.get("CC", "cc")), "-std=gnu11", "-Wall", "-Wextra",
                   "-Werror", "-Wno-unused-parameter", "-Wno-unused-function",
                   f"-I{directory}", str(harness), "-o", str(cls.executable)]
        result = subprocess.run(command, capture_output=True, text=True)
        if result.returncode:
            raise AssertionError(f"task map harness compilation failed:\n{result.stderr}")

    def run_case(self, case):
        result = subprocess.run([str(self.executable), case], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_set_and_get_round_trip(self):
        self.run_case("roundtrip")

    def test_a_zombie_is_never_recorded(self):
        self.run_case("zombie-setter-records-nothing")

    def test_an_exiting_task_that_still_runs_keeps_honoring_setters(self):
        self.run_case("exiting-task-keeps-honoring-setters")

    def test_a_task_reaped_between_the_check_and_the_store_leaves_no_entry(self):
        self.run_case("reaped-between-check-and-store")

    def test_a_task_that_becomes_a_zombie_after_the_store_is_erased(self):
        self.run_case("zombie-after-store-is-erased")

    def test_the_free_probe_erases_only_that_task(self):
        self.run_case("free-erases-the-entry")

    def test_fork_inherits_the_parents_group(self):
        self.run_case("fork-inherits")

    def test_fork_clears_a_stale_entry_at_a_reused_address(self):
        self.run_case("fork-clears-a-stale-entry")

    def test_a_reservation_makes_the_store_allocation_free(self):
        self.run_case("reserve-makes-the-set-allocation-free")

    def test_reservation_failure_is_reported_and_existing_entries_need_none(self):
        self.run_case("reserve-failure-is-reported")

    def test_an_unreserved_store_failure_warns_and_records_nothing(self):
        self.run_case("unreserved-failure-warns-and-records-nothing")

    def test_the_free_probe_erases_an_unused_reservation(self):
        self.run_case("free-erases-an-unused-reservation")

    def test_a_task_reaped_while_its_slot_is_reserved_leaves_no_slot(self):
        self.run_case("reaped-while-reserving")

    def test_a_task_that_becomes_a_zombie_while_reserving_keeps_its_entry(self):
        self.run_case("zombie-while-reserving-keeps-its-entry")

    def test_every_write_takes_the_lock_with_interrupts_off(self):
        self.run_case("every-write-locks-with-interrupts-off")

    def test_a_tasks_write_before_task_newtask_is_kept(self):
        self.run_case("new-task-move-is-kept")

    def test_a_tasks_write_to_the_default_group_before_task_newtask_is_kept(self):
        self.run_case("new-task-move-to-default-is-kept")

    def test_a_woken_task_gets_no_move_record(self):
        self.run_case("a-woken-task-is-not-recorded")

    def test_a_move_record_reservation_failure_is_reported(self):
        self.run_case("a-move-record-failure-is-reported")

    def test_a_task_reaped_while_its_move_record_is_reserved_leaves_no_slot(self):
        self.run_case("reaped-while-reserving-a-move-record")

    def test_the_free_probe_skips_the_lock_of_an_empty_record_array(self):
        self.run_case("the-free-probe-skips-an-empty-record-array")

    def test_the_free_probe_locks_the_record_array_only_for_a_task_with_a_slot(self):
        self.run_case("the-free-probe-locks-the-records-only-for-its-own")


if __name__ == "__main__":
    unittest.main()
