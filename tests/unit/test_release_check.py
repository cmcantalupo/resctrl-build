#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""The load-time kernel release check of compat/module.c."""
import errno
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = (ROOT / "compat/module.c").read_text()
INIT = SOURCE[SOURCE.index("static int __init resctrl_compat_init(void)"):
              SOURCE.index("module_init(resctrl_compat_init);")]


class ReleaseCheckTests(unittest.TestCase):
    def run_check(self, built, running):
        check = SOURCE[SOURCE.index("static int resctrl_compat_check_release"):
                       SOURCE.index("/* Upstream kernfs is built in")]
        code = f"""#include <errno.h>
#include <stdio.h>
#include <string.h>
static int logged;
#define pr_err(...) (logged++, printf(__VA_ARGS__))
{check}
int main(void) {{
    int ret = resctrl_compat_check_release("{built}", "{running}");
    printf("%d %d\\n", ret, logged);
    return 0;
}}
"""
        with tempfile.TemporaryDirectory(prefix="resctrl-release-") as tmp:
            binary = Path(tmp) / "check"
            result = subprocess.run(
                [*shlex.split(os.environ.get("CC", "cc")), "-std=gnu11", "-Wall",
                 "-Wextra", "-Werror", "-x", "c", "-", "-o", str(binary)],
                input=code, text=True, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            result = subprocess.run([str(binary)], text=True, capture_output=True,
                                    timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        return int(lines[-1].split()[0]), int(lines[-1].split()[1]), lines[:-1]

    def test_same_release_loads_silently(self):
        ret, logged, _ = self.run_check("6.8.0-147-generic", "6.8.0-147-generic")
        self.assertEqual((ret, logged), (0, 0))

    def test_other_release_is_refused_naming_both(self):
        for running in ("6.8.0-148-generic", "6.8.0-147-generic1", "6.8.0-147",
                        "", "5.14.0-687.el9.x86_64"):
            with self.subTest(running=running):
                ret, logged, lines = self.run_check("6.8.0-147-generic", running)
                self.assertEqual((ret, logged), (-errno.ENOEXEC, 1))
                self.assertIn("built for kernel 6.8.0-147-generic but "
                              f"this is kernel {running};", lines[0])

    def test_init_checks_the_running_kernel_before_any_other_step(self):
        call = ("resctrl_compat_check_release(UTS_RELEASE, "
                "init_utsname()->release)")
        self.assertIn(call, INIT)
        position = INIT.index(call)
        for step in ("boot_cpu_data", "resctrl_compat_hide_builtin",
                     "resctrl_compat_kernfs_init", "resctrl_compat_sched_init"):
            self.assertLess(position, INIT.index(step), step)
        # The refusal returns before any step that has to be undone.
        self.assertLess(INIT.index("return ret;", position),
                        INIT.index("boot_cpu_data"))

    def test_the_kernels_own_headers_supply_both_releases(self):
        self.assertIn("#include <generated/utsrelease.h>", SOURCE)
        self.assertIn("#include <linux/utsname.h>", SOURCE)
        self.assertNotIn("-DUTS_RELEASE", (ROOT / "Kbuild").read_text())


if __name__ == "__main__":
    unittest.main()
