#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Check local tracepoint registration/unwind, not kernel task semantics.

Compile the real discovery/init/exit helpers with ordered mocks. Injected map
entries test ownership and drain-before-destroy ordering, not a reachable leak:
module init currently registers these probes before exposing task assignment.
"""

import os
import pathlib
import shlex
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[2]


class SchedLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory(prefix="resctrl-build-sched-test-")
        cls.addClassCleanup(temporary.cleanup)
        directory = pathlib.Path(temporary.name)
        source = (ROOT / "compat/sched.c").read_text()
        # This tail contains only tracepoint discovery, initialization and exit.
        helpers = source[source.index("/* None of these tracepoints are exported. */"):]
        (directory / "sched_helpers.c").write_text(helpers)
        harness = pathlib.Path(__file__).with_name("sched_lifecycle_harness.c")
        cls.executables = []
        for configuration in ("fallback", "native"):
            executable = directory / f"sched_lifecycle_{configuration}"
            command = [*shlex.split(os.environ.get("CC", "cc")),
                       "-std=c11", "-Wall", "-Wextra", "-Werror",
                       "-Wno-unused-parameter", f"-I{directory}"]
            if configuration == "native":
                command.append("-DRESCTRL_COMPAT_USE_TASK_FIELDS")
            command.extend([str(harness), "-o", str(executable)])
            result = subprocess.run(command, capture_output=True, text=True)
            if result.returncode:
                raise AssertionError(f"lifecycle harness compilation failed:\n{result.stderr}")
            cls.executables.append(executable)

    def run_case(self, case):
        for executable in self.executables:
            with self.subTest(configuration=executable.name):
                result = subprocess.run([str(executable), case],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_switch_registration_failure_needs_no_unwind(self):
        self.run_case("fail-switch")

    def test_newtask_registration_failure_unwinds_switch(self):
        self.run_case("fail-newtask")

    def test_exit_registration_failure_drains_and_destroys_only_in_fallback(self):
        self.run_case("fail-exit")

    def test_free_registration_failure_unwinds_newtask_and_switch(self):
        self.run_case("fail-free")

    def test_normal_exit_unregisters_then_synchronizes_then_destroys(self):
        self.run_case("normal")

    def test_missing_switch_registers_nothing(self):
        self.run_case("missing-switch")

    def test_missing_newtask_registers_nothing(self):
        self.run_case("missing-newtask")

    def test_missing_exit_registers_nothing(self):
        self.run_case("missing-exit")

    def test_missing_free_registers_nothing(self):
        self.run_case("missing-free")


if __name__ == "__main__":
    unittest.main()
