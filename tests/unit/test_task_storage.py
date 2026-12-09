#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Compile the real storage selector/accessors with minimal task layouts.

Only the local host-config selection and accessor routing are tested. These
fixtures do not simulate Linux task copying, XArray internals or task lifetime.
"""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class TaskStorageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="resctrl-task-storage-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "compat").mkdir()
        # Keep the entire production prelude, substituting only unrelated
        # kernel compatibility includes. Its private Kconfig defines remain.
        (self.root / "compat/prelude.h").write_bytes(
            (ROOT / "compat/prelude.h").read_bytes())
        (self.root / "compat/kcompat.h").write_text("/* No kernel API needed. */\n")

    def check_storage(self, configs, native, *, force=False, fields=False, closid_only=False):
        code = r'''
#include <assert.h>
#include <stdint.h>
#include <string.h>
struct task_struct {
    unsigned int sentinel;
#if TEST_FIELDS
    uint32_t closid, rmid;
#elif TEST_CLOSID_ONLY
    int closid;
#endif
};
static unsigned int reads, writes, fallback_gets, fallback_sets;
#define READ_ONCE(value) (++reads, (value))
#define WRITE_ONCE(target, value) do { writes++; (target) = (value); } while (0)
#include <compat/prelude.h>

#if EXPECT_NATIVE
#ifndef RESCTRL_COMPAT_USE_TASK_FIELDS
#error Existing task fields were not selected
#endif
#else
#ifdef RESCTRL_COMPAT_USE_TASK_FIELDS
#error Unexpected native task-field selection
#endif
/* Link stubs only: verify routing without duplicating the fallback map. */
static unsigned int saved_closid, saved_rmid;
unsigned int resctrl_compat_task_closid(struct task_struct *t)
{ (void)t; fallback_gets++; return saved_closid; }
unsigned int resctrl_compat_task_rmid(struct task_struct *t)
{ (void)t; fallback_gets++; return saved_rmid; }
void resctrl_compat_task_get_ids(struct task_struct *t, unsigned int *c, unsigned int *r)
{ (void)t; fallback_gets++; *c = saved_closid; *r = saved_rmid; }
void resctrl_compat_task_set(struct task_struct *t, unsigned int c, unsigned int r)
{ (void)t; fallback_sets++; saved_closid = c; saved_rmid = r; }
#endif

int main(void)
{
    struct task_struct task = { .sentinel = 0x12345678 };
    const unsigned int c = 0xfedcba98, r = 0x87654321;
    unsigned int got_closid = 0, got_rmid = 0, gets;

    assert(!strcmp(RESCTRL_COMPAT_TASK_STORAGE, EXPECT_NATIVE ? "task_struct" : "xarray"));
    resctrl_compat_task_set(&task, c, r);
    assert(resctrl_compat_task_closid(&task) == c);
    assert(resctrl_compat_task_rmid(&task) == r);
    /* The context switch reads both IDs with one lookup, not two. */
    gets = fallback_gets;
    resctrl_compat_task_get_ids(&task, &got_closid, &got_rmid);
    assert(got_closid == c && got_rmid == r);
    assert(fallback_gets - gets == (EXPECT_NATIVE ? 0 : 1));
#if EXPECT_NATIVE
    assert(task.closid == c && task.rmid == r);
#elif TEST_FIELDS
    assert(!task.closid && !task.rmid);
#elif TEST_CLOSID_ONLY
    assert(!task.closid);
#endif
    resctrl_compat_task_set(&task, 0, 0);
    assert(!resctrl_compat_task_closid(&task) && !resctrl_compat_task_rmid(&task));
    resctrl_compat_task_get_ids(&task, &got_closid, &got_rmid);
    assert(!got_closid && !got_rmid);
    assert(task.sentinel == 0x12345678);
    assert(reads == (EXPECT_NATIVE ? 8 : 0));
    assert(writes == (EXPECT_NATIVE ? 4 : 0));
    assert(fallback_gets == (EXPECT_NATIVE ? 0 : 6));
    assert(fallback_sets == (EXPECT_NATIVE ? 0 : 2));
    return 0;
}
'''
        binary = self.root / "task_storage"
        command = [*shlex.split(os.environ.get("CC", "cc")), "-std=c11",
                   "-Wall", "-Wextra", "-Werror", "-Wstrict-prototypes",
                   "-I", str(self.root), f"-DEXPECT_NATIVE={int(native)}",
                   f"-DTEST_FIELDS={int(fields)}", f"-DTEST_CLOSID_ONLY={int(closid_only)}"]
        command += [f"-D{name}=1" for name in configs]
        if force:
            command.append("-DRESCTRL_COMPAT_FORCE_TASK_MAP")
        result = subprocess.run([*command, "-x", "c", "-", "-o", str(binary)],
                                input=code, text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = subprocess.run([str(binary)], text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_modern_config_uses_existing_fields(self):
        self.check_storage(("CONFIG_X86_CPU_RESCTRL",), True, fields=True)

    def test_legacy_config_uses_existing_fields(self):
        self.check_storage(("CONFIG_INTEL_RDT",), True, fields=True)

    def test_both_names_use_existing_fields(self):
        self.check_storage(("CONFIG_X86_CPU_RESCTRL", "CONFIG_INTEL_RDT"), True, fields=True)

    def test_private_resctrl_config_does_not_imply_host_fields(self):
        self.check_storage((), False)

    def test_allocation_only_config_does_not_supply_rmid(self):
        self.check_storage(("CONFIG_INTEL_RDT_A",), False, closid_only=True)

    def test_forced_map_wins_over_host_fields(self):
        for configs in ((), ("CONFIG_X86_CPU_RESCTRL",), ("CONFIG_INTEL_RDT",),
                        ("CONFIG_X86_CPU_RESCTRL", "CONFIG_INTEL_RDT")):
            with self.subTest(configs=configs):
                self.check_storage(configs, False, force=True, fields=bool(configs))


if __name__ == "__main__":
    unittest.main()
