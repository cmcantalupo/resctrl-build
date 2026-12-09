#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Exercise the local task-map key, not Linux exec or task lifetime algorithms.

Compile the real fallback helpers with scalar XArray/task mocks. Both exit probe
signatures, and both task_newtask signatures, are covered. The lifetime rules
(late setters, reaping, reservations) are checked by test_task_map.py; there is
no concurrency claim.
"""

import itertools
import os
import pathlib
import shlex
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[2]


class TaskIdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory(prefix="resctrl-build-task-identity-")
        cls.addClassCleanup(temporary.cleanup)
        directory = pathlib.Path(temporary.name)
        source = (ROOT / "compat/sched.c").read_text()
        start = source.index("/*\n * copy_process() makes a new task visible")
        end = source.index("/* None of these tracepoints are exported. */", start)
        (directory / "task_helpers.c").write_text(source[start:end])
        harness = pathlib.Path(__file__).with_name("task_identity_harness.c")
        cls.executables = []
        for group_dead, newtask_u64 in itertools.product((False, True), repeat=2):
            executable = directory / f"task_identity_{int(group_dead)}{int(newtask_u64)}"
            command = [*shlex.split(os.environ.get("CC", "cc")),
                       "-std=c11", "-Wall", "-Wextra", "-Werror",
                       "-Wno-unused-parameter", "-Wstrict-prototypes",
                       f"-I{directory}"]
            if group_dead:
                command.append("-DRESCTRL_COMPAT_HAVE_SCHED_EXIT_GROUP_DEAD")
            if newtask_u64:
                command.append("-DRESCTRL_COMPAT_HAVE_TASK_NEWTASK_U64")
            command.extend([str(harness), "-o", str(executable)])
            result = subprocess.run(command, capture_output=True, text=True, timeout=60)
            if result.returncode:
                raise AssertionError(f"task harness compilation failed:\n{result.stderr}")
            cls.executables.append(executable)

    def run_case(self, case):
        for executable in self.executables:
            with self.subTest(signature=executable.name):
                result = subprocess.run([str(executable), case],
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_assignment_and_zero_reset(self):
        self.run_case("assignment")

    def test_exec_identity_change_does_not_transfer_ids_to_reused_tid(self):
        self.run_case("exec")

    def test_reset_erases_original_entry_after_tid_change(self):
        self.run_case("reset-renumbered")

    def test_free_erases_original_entry_after_tid_change(self):
        self.run_case("free-renumbered")

    def test_exit_erases_original_entry_after_tid_change(self):
        self.run_case("exit-renumbered")

    def test_fork_reads_renumbered_parent_without_sharing_entry(self):
        self.run_case("fork-renumbered")

    def test_io_uring_and_vhost_workers_start_in_their_creators_group(self):
        self.run_case("io-worker")

    def test_exiting_parent_assignment_is_not_replaced_with_default(self):
        self.run_case("exiting-move")

    def test_allocation_failure_and_allocation_free_reset_are_unchanged(self):
        self.run_case("allocation")


if __name__ == "__main__":
    unittest.main()
