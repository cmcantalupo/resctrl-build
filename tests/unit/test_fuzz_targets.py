#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Replay the fuzz targets' seeds and saved inputs without libFuzzer.

tests/fuzz/build.py builds each target with replay.c instead of libFuzzer, so
a C compiler is enough. The seeds must still reach the code they were made
for, and every input under tests/fuzz/regression/<target>/ must pass: those
are inputs that once found a bug.
"""

import importlib.util
import pathlib
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[2]
FUZZ = ROOT / "tests/fuzz"


def load_build():
    spec = importlib.util.spec_from_file_location("fuzz_build", FUZZ / "build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FuzzTargetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory(prefix="resctrl-build-fuzz-")
        cls.addClassCleanup(temporary.cleanup)
        cls.out = pathlib.Path(temporary.name)
        cls.build = load_build()
        try:
            cls.build.build(cls.out, "replay", report=True)
        except subprocess.CalledProcessError as error:
            raise AssertionError(f"fuzz target compilation failed: {error}") from error

    def replay(self, target, inputs):
        result = subprocess.run([str(self.out / f"fuzz_{target}-replay"), *map(str, inputs)],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stderr.splitlines()

    def seeds(self, target):
        return sorted((self.out / "seeds" / target).iterdir())

    def test_pmt_seeds_reach_a_group_and_the_unknown_guid_path(self):
        seeds = self.seeds("pmt_dvsec")
        results = dict(zip((seed.name for seed in seeds), self.replay("pmt_dvsec", seeds)))
        self.assertEqual(results["cwf-energy-barid"], "group 2")
        self.assertEqual(results["cwf-perf-barid"], "group 2")
        for name in ("cwf-energy-vsec", "cwf-energy-local", "dmr-energy-barid"):
            self.assertEqual(results[name], "group 1", name)
        self.assertEqual(results["unknown-guid"], "error -2")

    def test_pmt_boundary_seeds_exercise_the_overflow_rejections(self):
        seeds = [self.out / "seeds" / "pmt_dvsec" / f"{name}"
                 for name in ("high-bar", "bar-start-overflow",
                              "bar-end-overflow")]
        results = dict(zip((seed.name for seed in seeds),
                           self.replay("pmt_dvsec", seeds)))
        # A full-width start outside the shifted pages maps; the two others
        # are rejected by the overflows of start + offset and of base + size.
        self.assertEqual(results["high-bar"], "group 1")
        self.assertEqual(results["bar-start-overflow"], "error -2")
        self.assertEqual(results["bar-end-overflow"], "error -2")

    def test_task_map_seeds_keep_the_model(self):
        seeds = self.seeds("task_map")
        results = dict(zip((seed.name for seed in seeds), self.replay("task_map", seeds)))
        for name, result in results.items():
            self.assertTrue(result.startswith("ok "), f"{name}: {result}")
        # Three tasks writes before task_newtask, each kept by the probe.
        self.assertEqual(results["new-task-moves"], "ok kept=3")

    def test_empty_and_short_inputs(self):
        empty = self.out / "empty"
        empty.write_bytes(b"")
        short = self.out / "short"
        short.write_bytes(b"\x07\x01")
        for target in self.build.TARGETS:
            with self.subTest(target=target):
                self.replay(target, [empty, short])

    def test_regression_inputs(self):
        for target in self.build.TARGETS:
            directory = FUZZ / "regression" / target
            inputs = sorted(directory.iterdir()) if directory.is_dir() else []
            with self.subTest(target=target):
                if inputs:
                    self.replay(target, inputs)


if __name__ == "__main__":
    unittest.main()
