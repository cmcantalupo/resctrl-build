#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""compat/module.c's init and exit, compiled against mocked kernel APIs.

The kernel's resctrl type is hidden only when it is the built-in one, a
failed kernfs allocation fails the load, real-time kernels are refused, and
every failure leaves the kernel's type registered.
"""
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]

MOCKS = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

#define KBUILD_MODNAME "resctrl_compat"
#define RESCTRL_BUILD_UPSTREAM "v7.3"
#define RESCTRL_BUILD_KERNFS "v7.3"
#define RESCTRL_COMPAT_FS_NAME "resctrl"
#define RESCTRL_COMPAT_TASK_STORAGE "task_struct"
#define RESCTRL_COMPAT_PMT_DISCOVERY "PCI DVSEC"
#define RESCTRL_COMPAT_HAVE_KERNFS_SHOW
#define RESCTRL_COMPAT_HAVE_KERNFS_LOCKS
#define UTS_RELEASE "7.3.0"
#define GFP_KERNEL 0
#define X86_VENDOR_INTEL 0
#define __init
#define __exit
#define module_param(name, type, perm)
#define MODULE_PARM_DESC(name, text)
#define module_init(fn)
#define module_exit(fn)
#define MODULE_LICENSE(text)
#define MODULE_DESCRIPTION(text)
#define pr_err(...) ((void)0)
#define pr_info(...) ((void)0)

static bool real_time;
#define IS_ENABLED(option) is_enabled(#option)
static bool is_enabled(const char *option)
{
    return !strcmp(option, "CONFIG_X86_CPU_RESCTRL") ||
           (real_time && !strcmp(option, "CONFIG_PREEMPT_RT"));
}

struct module { const char *name; int refs; };
#define module_name(mod) ((mod)->name)
static void module_put(struct module *mod)
{
    if (mod) {
        assert(mod->refs > 0);
        mod->refs--;
    }
}

struct super_block;
struct file_system_type { const char *name; struct module *owner; };
/* The type that holds the name "resctrl", and its mounts. */
static struct file_system_type *registered;
static int mounts, lookups, unregisters;
static struct file_system_type *get_fs_type(const char *name)
{
    assert(!strcmp(name, "resctrl"));
    lookups++;
    if (registered && registered->owner)
        registered->owner->refs++;
    return registered;
}
static int unregister_filesystem(struct file_system_type *fs)
{
    assert(fs == registered);
    registered = NULL;
    unregisters++;
    return 0;
}
static int register_filesystem(struct file_system_type *fs)
{
    assert(!registered);
    registered = fs;
    return 0;
}
static void iterate_supers_type(struct file_system_type *fs,
                                void (*fn)(struct super_block *, void *), void *arg)
{
    for (int i = 0; i < mounts; i++)
        fn(NULL, arg);
}

struct kernfs_node;
struct kobject { struct kernfs_node *sd; };
static struct kobject *fs_kobj;
static struct kernfs_node *kernfs_find_and_get(struct kernfs_node *dir, const char *name)
{ return NULL; }
static void kernfs_put(struct kernfs_node *kn) {}
static int sysfs_create_mount_point(struct kobject *kobj, const char *name) { return 0; }
static void sysfs_remove_mount_point(struct kobject *kobj, const char *name) {}

struct new_utsname { const char *release; };
static struct new_utsname uts = { UTS_RELEASE };
static struct new_utsname *init_utsname(void) { return &uts; }
struct cpuinfo_x86 { int x86_vendor; };
static struct cpuinfo_x86 boot_cpu_data;

static int cache, locks_storage, cacheinfo_inits;
static void *resctrl_compat_kernfs_node_cache, *resctrl_compat_kernfs_iattrs_cache;
static void *resctrl_compat_kernfs_locks;
static bool fail_locks;
static void resctrl_compat_kernfs_init(void)
{
    resctrl_compat_kernfs_node_cache = &cache;
    resctrl_compat_kernfs_iattrs_cache = &cache;
    resctrl_compat_kernfs_locks = fail_locks ? NULL : &locks_storage;
}
static void rcu_barrier(void) {}
static void kmem_cache_destroy(void *cache) {}
static void kfree(const void *p) {}
static char *kstrdup(const char *s, int gfp) { return NULL; }
static int resctrl_compat_cacheinfo_init(void) { cacheinfo_inits++; return 0; }
static void resctrl_compat_cacheinfo_exit(void) {}
static int resctrl_compat_sched_init(void) { return 0; }
static void resctrl_compat_sched_exit(void) {}
static int resctrl_compat_upstream_setup(char *s) { return 0; }
static int resctrl_compat_upstream_init(void) { return 0; }
static void resctrl_compat_upstream_exit(void) {}
void resctrl_cpu_detect(struct cpuinfo_x86 *c) {}
"""

MAIN = r"""
int main(void)
{
    struct module other = { .name = "resctrl_other" };
    struct file_system_type builtin = { .name = "resctrl" };
    struct file_system_type foreign = { .name = "resctrl", .owner = &other };

    /* Another build's type keeps its name, and its module reference is returned. */
    registered = &foreign;
    assert(resctrl_compat_init() == -EBUSY);
    assert(registered == &foreign && !unregisters && !other.refs && !cacheinfo_inits);

    /* A mounted built-in type is registered again. */
    registered = &builtin;
    mounts = 1;
    assert(resctrl_compat_init() == -EBUSY);
    assert(registered == &builtin && !cacheinfo_inits);
    mounts = 0;

    /* kernfs's lock allocation failed: the load fails before cacheinfo. */
    fail_locks = true;
    assert(resctrl_compat_init() == -ENOMEM);
    assert(registered == &builtin && !cacheinfo_inits);
    fail_locks = false;

    /* Real-time kernels are refused before the type is looked up. */
    real_time = true;
    lookups = 0;
    assert(resctrl_compat_init() == -EOPNOTSUPP);
    assert(!lookups && registered == &builtin);
    real_time = false;

    /* Hidden while loaded, back after unload. */
    assert(resctrl_compat_init() == 0);
    assert(!registered && cacheinfo_inits == 1);
    resctrl_compat_exit();
    assert(registered == &builtin);
    return 0;
}
"""


class ModuleInitTests(unittest.TestCase):
    def test_init_failures_leave_the_kernels_type_registered(self):
        source = (ROOT / "compat/module.c").read_text()
        source = re.sub(r"^#include .*$", "", source, flags=re.M)
        with tempfile.TemporaryDirectory() as directory:
            binary = str(Path(directory) / "module_init")
            result = subprocess.run(
                [*shlex.split(os.environ.get("CC", "cc")), "-std=gnu11", "-Wall", "-Wextra",
                 "-Werror", "-Wno-unused-parameter", "-Wno-unused-function",
                 "-x", "c", "-", "-o", binary],
                input=MOCKS + source + MAIN, text=True, capture_output=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            result = subprocess.run([binary], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
