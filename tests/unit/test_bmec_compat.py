#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Test the missing-API stub and its source-review boundary, not Linux algorithms."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
CHECK = ROOT / "scripts/check-kernfs-compat.py"
API = "resctrl_compat_kernfs_show"
HEADER = "include/resctrl_compat/linux/resctrl_compat_kernfs.h"
CALLER = "fs/resctrl/rdtgroup.c"
# Only the integration boundary: no feature detection or kernfs implementation.
BMEC = '''void resctrl_bmec_files_show(struct rdt_resource *r,
                                    struct resctrl_compat_kernfs_node *l3_mon_kn, bool show)
{
    struct resctrl_compat_kernfs_node *kn_config;
    kn_config = resctrl_compat_kernfs_find_and_get(l3_mon_kn, "mbm_total_bytes_config");
    if (kn_config) {
        resctrl_compat_kernfs_show(kn_config, show);
        resctrl_compat_kernfs_put(kn_config);
    }
    kn_config = resctrl_compat_kernfs_find_and_get(l3_mon_kn, "mbm_local_bytes_config");
    if (kn_config) {
        resctrl_compat_kernfs_show(kn_config, show);
        resctrl_compat_kernfs_put(kn_config);
    }
}
'''


class BmecCompatibilityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="resctrl-bmec-compat-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.write(HEADER, "/* old private kernfs */\n")
        self.write(CALLER, BMEC)

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return path

    def check(self, success=True):
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        result = subprocess.run(["python3", str(CHECK), str(self.root)],
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        if not success:
            self.assertIn("review the compat stub", result.stderr)
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_existing_calls_resolve_to_native_api_or_diagnosed_stub(self):
        self.write("linux/bug.h", "#define WARN_ON_ONCE(c) ((void)(warned |= !!(c)))\n")
        self.write("resctrl_compat/linux/resctrl_compat_kernfs.h", '''#include <stdbool.h>
struct resctrl_compat_kernfs_node { int id; };
#ifdef RESCTRL_COMPAT_HAVE_KERNFS_SHOW
void resctrl_compat_kernfs_show(struct resctrl_compat_kernfs_node *, bool);
#endif
''')
        code = f'''#include <assert.h>
static int warned;
#include "{ROOT / 'compat/include/resctrl_compat/kernfs.h'}"
''' + '''
#ifdef RESCTRL_COMPAT_HAVE_KERNFS_SHOW
static int calls;
static struct resctrl_compat_kernfs_node *seen;
static bool visible;
void resctrl_compat_kernfs_show(struct resctrl_compat_kernfs_node *kn, bool show)
{ calls++; seen = kn; visible = show; }
#endif
int main(void)
{
    struct resctrl_compat_kernfs_node node = {7};
    resctrl_compat_kernfs_show(&node, false);
#ifdef RESCTRL_COMPAT_HAVE_KERNFS_SHOW
    assert(calls == 1 && seen == &node && !visible && !warned);
#else
    assert(warned == 1);
#endif
    resctrl_compat_kernfs_show(&node, true);
#ifdef RESCTRL_COMPAT_HAVE_KERNFS_SHOW
    assert(calls == 2 && seen == &node && visible && !warned);
#else
    assert(warned == 1);
#endif
    assert(node.id == 7);
    return 0;
}
'''
        for native in (False, True):
            with self.subTest(native=native):
                binary = self.root / "stub"
                result = subprocess.run(
                    [*shlex.split(os.environ.get("CC", "cc")), "-std=gnu11", "-Wall", "-Wextra",
                     "-Werror", "-Wno-unused-parameter", "-DRESCTRL_COMPAT_HAVE_KERNFS_ROOT_TO_NODE",
                     "-I", str(self.root), *(["-DRESCTRL_COMPAT_HAVE_KERNFS_SHOW"] if native else []),
                     "-x", "c", "-", "-o", str(binary)], input=code, text=True,
                    capture_output=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                subprocess.run([str(binary)], check=True, capture_output=True, timeout=10)

    def test_known_blocks_pass_without_rewriting_and_ignore_formatting(self):
        self.check()
        formatted = BMEC.replace("if (kn_config)", "if /* comment */\n(kn_config)")
        formatted = formatted.replace("bool show)", "bool show)\n/* } */")
        formatted = formatted.replace("\n    struct", '\n    const char *ignored = "} resctrl_compat_kernfs_show";\n    struct', 1)
        self.write(CALLER, formatted + "// resctrl_compat_kernfs_show(fake, true);\n")
        self.check()

    def test_new_calls_and_indirect_references_fail_in_each_consumer_area(self):
        for name in (CALLER, "fs/resctrl/monitor.c", "arch/x86/resctrl/core.c",
                     "include/resctrl_compat/linux/resctrl.h"):
            for extra in (f"void extra(void) {{ {API}(0, true); }}\n",
                          f"void *callback = {API};\n",
                          "void extra(void) { resctrl_compat_kernfs_\\\nshow(0, true); }\n"):
                with self.subTest(name=name, extra=extra):
                    self.write(name, (BMEC if name == CALLER else "") + extra)
                    self.check(False)
                    if name != CALLER:
                        (self.root / name).unlink()
                    self.write(CALLER, BMEC)

    def test_changed_blocks_and_helper_require_review(self):
        mutations = (
            BMEC.replace('"mbm_total_bytes_config"', '"intel_file"'),
            BMEC.replace("if (kn_config)", "if (true)", 1),
            BMEC.replace("(kn_config, show)", "(l3_mon_kn, show)", 1),
            BMEC.replace("void resctrl_bmec_files_show", "void other_function"),
            BMEC.replace("\n    struct", f"\n    {API}(l3_mon_kn, show);\n    struct", 1),
            BMEC + BMEC,
            BMEC[:-2],
        )
        for changed in mutations:
            with self.subTest(changed=changed):
                self.write(CALLER, changed)
                self.check(False)

    def test_real_private_api_does_not_impose_stub_restrictions(self):
        self.write(CALLER, f"void new_consumer(void) {{ {API}(0, true); }}\n")
        # Merely mentioning the API in a comment must not suppress the check.
        self.write(HEADER, f"/* void {API}(void); */\n")
        self.check(False)
        self.write(HEADER, f"void {API}(struct kernfs_node *, bool);\n")
        self.check()

    def test_missing_header_does_not_silently_pass(self):
        (self.root / HEADER).unlink()
        self.check(False)

    def test_no_consumer_dependency_needs_no_approved_blocks(self):
        self.write(CALLER, "void older_consumer(void) {}\n")
        self.check()

    def test_empty_directories_are_refused_outside_kernfs_on_any_kernfs(self):
        empty_dir = "resctrl_compat_kernfs_create_empty_dir"
        self.write(HEADER, f"struct kernfs_node *{empty_dir}(struct kernfs_node *, const char *);\n")
        self.write("fs/kernfs/dir.c", f"struct kernfs_node *{empty_dir}(struct kernfs_node *p, const char *n);\n")
        self.check()
        for header in (f"/* old private kernfs */\n{empty_dir}\n", f"void {API}(struct kernfs_node *, bool);\n"):
            for name in (CALLER, "arch/x86/resctrl/core.c", "include/resctrl_compat/linux/resctrl.h"):
                with self.subTest(header=header, name=name):
                    self.write(HEADER, header)
                    self.write(name, (BMEC if name == CALLER else "") +
                               f"void extra(void) {{ {empty_dir}(0, \"info\"); }}\n")
                    self.check(False)
                    if name != CALLER:
                        (self.root / name).unlink()
                    self.write(CALLER, BMEC)


if __name__ == "__main__":
    unittest.main()
