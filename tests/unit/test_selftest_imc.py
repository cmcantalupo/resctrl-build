#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Test the carried iMC-name patch and its build/cache integration only.

Compile the actual changed selector from the patch, not a second implementation.
No perf events, upstream bandwidth algorithms or privileged runners are executed.
"""
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
PATCH = ROOT / "tests/selftests-imc.patch"
BUILD = ROOT / "tests/build-selftests.sh"
MATRIX = ROOT / "tests/os-matrix/build.sh"


def patch_sides():
    text = PATCH.read_text()
    match = re.search(r"^@@ -(\d+),(\d+) \+(\d+),(\d+) @@\n", text, re.M)
    lines = text[match.end():].splitlines(True)
    before = "".join(line[1:] for line in lines if line.startswith((" ", "-")))
    after = "".join(line[1:] for line in lines if line.startswith((" ", "+")))
    assert len(before.splitlines()) == int(match[2])
    assert len(after.splitlines()) == int(match[4])
    padding = "\n" * (int(match[1]) - 1)
    return padding + before, padding + after


class SelftestImcTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="resctrl selftest imc ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.before, self.after = patch_sides()

    def selector(self, source):
        selector = source.split("while ((ep = readdir(dp))) {\n", 1)[1]
        selector = selector.split("\n\t\t\t\tsprintf", 1)[0]
        code = r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define UNCORE_IMC "uncore_imc"
static int selected(char *name)
{
    struct { char *d_name; } entry = { name }, *ep = &entry;
    char *temp;
    for (int once = 0; once < 1; once++) {
''' + selector + r'''
            return 1;
        }
    }
    return 0;
}
int main(int argc, char **argv)
{
    if (argc != 3)
        return 2;
    size_t size = strlen(argv[1]) + 1;
    int padded = strcmp(argv[2], "exact") != 0;
    char *name = malloc(size + padded);
    if (!name)
        return 2;
    memcpy(name, argv[1], size);
    if (padded)
        name[size] = argv[2][0];
    printf("%d\n", selected(name));
    free(name);
    return 0;
}
'''
        source_file = self.root / "selector.c"
        source_file.write_text(code)
        binary = self.root / "selector"
        subprocess.run([*shlex.split(os.environ.get("CC", "cc")), "-std=gnu11",
                        "-Wall", "-Wextra", "-Werror", str(source_file),
                        "-o", str(binary)], check=True, capture_output=True)
        return binary

    def select(self, binary, name, padding="exact"):
        result = subprocess.run([str(binary), name, padding], check=True,
                                capture_output=True, text=True, timeout=10)
        return int(result.stdout)

    def test_baseline_bare_name_depends_on_byte_after_nul(self):
        binary = self.selector(self.before)
        self.assertEqual(self.select(binary, "uncore_imc", "x"), 0)
        self.assertEqual(self.select(binary, "uncore_imc", "9"), 1)

    def test_patched_selector_handles_exact_sized_names(self):
        binary = self.selector(self.after)
        for name in ("uncore_imc", "uncore_imc_0", "uncore_imc_12"):
            for padding in ("exact", "x", "9"):
                with self.subTest(name=name, padding=padding):
                    self.assertEqual(self.select(binary, name, padding), 1)
        for name in ("", "uncore", "uncore_im", "uncore_imc_",
                     "uncore_imc_free_running", "uncore_imc_free_running_0",
                     "uncore_imc0", "uncore_imcX1", "other_uncore_imc_0"):
            with self.subTest(name=name):
                self.assertEqual(self.select(binary, name), 0)

    def apply(self, source):
        target = self.root / "tools/testing/selftests/resctrl/resctrl_val.c"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source)
        # Execute the real builder's pending-fix block, without archive/build.
        block = BUILD.read_text().split("imc_patch=", 1)[1].split("\nmake -C", 1)[0]
        result = subprocess.run(["bash", "-eu", "-c", "imc_patch=" + block],
                                env=dict(os.environ, here=str(ROOT / "tests"),
                                         out=str(self.root), rev="fixture"),
                                capture_output=True, text=True, timeout=10)
        return result, target.read_text()

    def test_builder_applies_patch_and_accepts_already_fixed_source(self):
        result, source = self.apply(self.before)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(source, self.after)
        result, source = self.apply(self.after)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("already present", result.stdout)
        self.assertEqual(source, self.after)

    def test_builder_rejects_conflicting_source(self):
        conflicting = self.before.replace("temp = temp + sizeof(UNCORE_IMC);",
                                          "temp += 123;")
        result, source = self.apply(conflicting)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("conflicts", result.stderr)
        self.assertEqual(source, conflicting)

    def test_patch_id_tracks_inputs_not_checkout_path(self):
        other = self.root / "tests"
        other.mkdir()
        for name in (BUILD.name, PATCH.name, "selftests-fstype.patch"):
            shutil.copy2(ROOT / "tests" / name, other / name)

        def patch_id(script):
            return subprocess.check_output(["bash", str(script), "--patch-id"], text=True)

        original = patch_id(BUILD)
        self.assertRegex(original, r"^[0-9a-f]{64}\n$")
        self.assertEqual(original, patch_id(other / BUILD.name))
        for name in (BUILD.name, PATCH.name, "selftests-fstype.patch"):
            path = other / name
            previous = path.read_text()
            path.write_text(previous + "\n")
            self.assertNotEqual(original, patch_id(other / BUILD.name))
            path.write_text(previous)

    def test_matrix_rebuilds_cache_without_matching_patch_id(self):
        function = re.search(r"^build_selftests\(\) \{\n.*?^\}",
                             MATRIX.read_text(), re.M | re.S)[0]
        directory = self.root / "selftests"
        directory.mkdir()
        binary = directory / "resctrl_tests"
        binary.touch(mode=0o755)
        (directory / "resctrl_tests.rev").write_text("fixture\n")
        expected = subprocess.check_output(["bash", str(BUILD), "--patch-id"], text=True)
        for stamp, rebuild in ((None, True), ("old\n", True), (expected, False)):
            with self.subTest(stamp=stamp):
                if stamp is not None:
                    (directory / "resctrl_tests.patch-id").write_text(stamp)
                marker = self.root / "rebuilt"
                marker.unlink(missing_ok=True)
                code = function + r'''
git() { echo fixture; }
docker_fixture() { touch "$out/rebuilt"; }
DOCKER=docker_fixture
proxy_env=() ids=()
build_selftests
'''
                result = subprocess.run(["bash", "-eu", "-c", code],
                                        env=dict(os.environ, out=str(self.root),
                                                 src=str(ROOT), linux="/unused",
                                                 UPSTREAM_REV="fixture"),
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(marker.exists(), rebuild)


if __name__ == "__main__":
    unittest.main()
