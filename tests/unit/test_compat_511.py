#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Compile changed adapters with old/new API fixtures, not Linux algorithms."""
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class Compatibility511Tests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="resctrl-compat-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def header(self, name, text=""):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def compile_run(self, code, *flags):
        binary = self.root / "test"
        result = subprocess.run(
            [*shlex.split(os.environ.get("CC", "cc")), "-std=gnu11", "-Wall", "-Wextra",
             "-Werror", "-Wno-unused-parameter", "-I", str(self.root), *flags,
             "-x", "c", "-", "-o", str(binary)], input=code, text=True,
            capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = subprocess.run([str(binary)], text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_switch_callback_matches_both_target_signatures(self):
        source = (ROOT / "compat/sched.c").read_text()
        callback = source[source.index("static void notrace resctrl_compat_probe_switch"):
                          source.index("/*\n * copy_process() makes a new task visible")]
        for modern in (False, True):
            with self.subTest(modern=modern):
                signature = ", unsigned int" if modern else ""
                self.compile_run("""#include <assert.h>
#include <stdbool.h>
#define notrace
struct task_struct { int id; };
static struct task_struct *seen;
static void resctrl_arch_sched_in(struct task_struct *next) { seen = next; }
""" + callback + f"""
int main(void) {{
    struct task_struct prev = {{1}}, next = {{2}};
    void (*callback)(void *, bool, struct task_struct *, struct task_struct *{signature})
        = resctrl_compat_probe_switch;
    callback(0, false, &prev, &next{', 3' if modern else ''});
    assert(seen == &next);
    return 0;
}}
""", *(["-DRESCTRL_COMPAT_HAVE_SCHED_SWITCH_PREV_STATE"] if modern else []))

    def test_sleepable_once_adapter_serializes_and_defers_to_host(self):
        source = (ROOT / "compat/kcompat.h").read_text()
        adapter = source[source.index("#include <linux/once.h>"):
                         source.index("/* AMD-only resctrl features")]
        self.header("linux/once.h")
        self.header("linux/mutex.h", """#include <pthread.h>
#define DEFINE_MUTEX(name) pthread_mutex_t name = PTHREAD_MUTEX_INITIALIZER
#define mutex_lock(p) assert(!pthread_mutex_lock(p))
#define mutex_unlock(p) assert(!pthread_mutex_unlock(p))
""")
        self.compile_run("""#include <assert.h>
#include <stdbool.h>
#include <pthread.h>
#include <stdatomic.h>
""" + adapter + """
static int calls;
static atomic_int winners;
static void once_callback(int value) { assert(value == 42); calls++; }
static void *worker(void *unused)
{
    if (DO_ONCE_SLEEPABLE(once_callback, 42)) atomic_fetch_add(&winners, 1);
    return unused;
}
int main(void)
{
    pthread_t threads[16];
    for (int i = 0; i < 16; i++) assert(!pthread_create(&threads[i], 0, worker, 0));
    for (int i = 0; i < 16; i++) assert(!pthread_join(threads[i], 0));
    assert(calls == 1 && winners == 1);
    return 0;
}
""", "-pthread")
        self.header("linux/once.h", "#define DO_ONCE_SLEEPABLE(...) 42\n")
        self.compile_run("#include <assert.h>\n" + adapter +
                         "int main(void) { assert(DO_ONCE_SLEEPABLE(unused) == 42); }\n")

    def test_kernfs_root_adapter_and_conditional_teardown(self):
        source = (ROOT / "compat/module.c").read_text()
        teardown = source[source.index("static void resctrl_compat_destroy_kernfs(void)"):
                          source.index("static int __init resctrl_compat_init(void)")]
        self.header("linux/bug.h", "#define WARN_ON_ONCE(condition) ((void)(condition))\n")
        for modern in (False, True):
            with self.subTest(modern=modern):
                self.header("resctrl_compat/linux/resctrl_compat_kernfs.h", """
    #include <stdbool.h>
struct resctrl_compat_kernfs_node { int id; };
struct resctrl_compat_kernfs_root { struct resctrl_compat_kernfs_node *kn; };
""" + ("#define resctrl_compat_kernfs_root_to_node(root) ((root)->kn)\n" if modern else ""))
                self.compile_run("""#include <assert.h>
static int drained, destroyed;
static void *resctrl_compat_kernfs_iattrs_cache, *resctrl_compat_kernfs_node_cache;
static void rcu_barrier(void) { drained = 1; }
static void kmem_cache_destroy(void *cache) { assert(drained); destroyed++; }
""" + ("""static void *resctrl_compat_kernfs_locks;
static int freed;
static void kfree(void *locks) { assert(destroyed == 2); freed++; }
""" if modern else "") + teardown +
                    f'#include "{ROOT / "compat/include/resctrl_compat/kernfs.h"}"\n' + """
int main(void) {
    struct resctrl_compat_kernfs_node node = {7};
    struct resctrl_compat_kernfs_root root = {&node};
    assert(resctrl_compat_kernfs_root_to_node(&root) == &node);
    resctrl_compat_destroy_kernfs();
    assert(destroyed == 2);
""" + ("assert(freed == 1);\n" if modern else "") + "return 0; }\n",
                    *(["-DRESCTRL_COMPAT_HAVE_KERNFS_ROOT_TO_NODE", "-DRESCTRL_COMPAT_HAVE_KERNFS_LOCKS"]
                      if modern else []))

    def test_nohz_adapter_uses_exported_policy_without_losing_domain_or_exclusion(self):
        source = (ROOT / "compat/kcompat.h").read_text()
        adapter = source[source.index("#if defined(CONFIG_NO_HZ_FULL)"):
                         source.index("#ifndef RESCTRL_COMPAT_HAVE_X86_VFM")]
        patch = (ROOT / "patches/0007-resctrl-exported-housekeeping.patch").read_text()
        body = "".join(line[1:] for line in patch.splitlines(True)
                       if line.startswith(" ") or (line.startswith("+") and not line.startswith("+++")))
        self.header("linux/tick.h")
        self.header("linux/sched/isolation.h")
        for fallback, typed in ((True, False), (True, True), (False, False)):
            with self.subTest(fallback=fallback, typed=typed):
                flags = ["-DCONFIG_NO_HZ_FULL"]
                if fallback:
                    flags.append("-DRESCTRL_COMPAT_NEED_NOHZ_FULL_MASK")
                if typed:
                    flags.append("-DRESCTRL_COMPAT_HAVE_HK_TYPE_TICK")
                masks = """#include <assert.h>
#include <stdbool.h>
struct cpumask { unsigned int bits; };
enum { nr_cpu_ids = 4, HK_FLAG_TICK = 32, HK_TYPE_TICK = 3 };
static bool enabled;
static bool tick_nohz_full_enabled(void) { return enabled; }
static bool cpumask_test_cpu(int cpu, const struct cpumask *mask)
{ return (mask->bits >> cpu) & 1; }
static unsigned int cpumask_any_but(const struct cpumask *mask, int exclude)
{ for (int i = 0; i < nr_cpu_ids; i++) if (i != exclude && cpumask_test_cpu(i, mask)) return i; return nr_cpu_ids; }
#define for_each_cpu_and(cpu, mask, other) \\
    for ((cpu) = 0; (cpu) < nr_cpu_ids; (cpu)++) \\
        if (cpumask_test_cpu(cpu, mask) && cpumask_test_cpu(cpu, other))
"""
                if fallback:
                    masks += f"""static const struct cpumask housekeeping = {{8}};
static const struct cpumask *housekeeping_cpumask(int kind)
{{ assert(kind == {'HK_TYPE_TICK' if typed else 'HK_FLAG_TICK'}); return &housekeeping; }}
"""
                else:
                    masks += """static const struct cpumask full = {6};
#define tick_nohz_full_mask (&full)
static unsigned int cpumask_any_andnot_but(const struct cpumask *mask,
    const struct cpumask *other, int exclude)
{ struct cpumask candidates = {mask->bits & ~other->bits}; return cpumask_any_but(&candidates, exclude); }
static bool tick_nohz_full_cpu(int cpu)
{ return enabled && cpumask_test_cpu(cpu, tick_nohz_full_mask); }
"""
                self.compile_run(masks + adapter + """
static unsigned int choose(const struct cpumask *mask, int exclude_cpu)
{ unsigned int cpu;
""" + body + "}\n" + f"""
int main(void) {{
    struct cpumask all = {{15}}, isolated = {{6}}, empty = {{0}};
    enabled = true;
    assert(choose(&all, -1) == {3 if fallback else 0});
    assert(choose(&all, {3 if fallback else 0}) == {0 if fallback else 3});
    assert(choose(&isolated, 1) == 2);
    assert(choose(&empty, -1) == nr_cpu_ids);
    assert(tick_nohz_full_cpu(1) && !tick_nohz_full_cpu(3));
    enabled = false;
    assert(choose(&all, -1) == 0 && !tick_nohz_full_cpu(1));
    return 0;
}}
""", *flags)

    def test_new_task_check_reads_the_target_state_field(self):
        source = (ROOT / "compat/prelude.h").read_text()
        check = source[source.index("#ifdef RESCTRL_COMPAT_HAVE_TASK_UNDERSCORE_STATE"):]
        check = check[:check.index("#endif") + len("#endif")]
        for modern in (False, True):
            with self.subTest(modern=modern):
                field = "unsigned int __state;" if modern else "volatile long state;"
                self.compile_run(f"""#include <assert.h>
#define READ_ONCE(x) (x)
#define TASK_NEW 0x0800
struct task_struct {{ {field} }};
""" + check + """
int main(void) {
    struct task_struct new_task = { TASK_NEW }, woken = { 0 };
    assert(resctrl_compat_task_is_new(&new_task) && !resctrl_compat_task_is_new(&woken));
    return 0;
}
""", *(["-DRESCTRL_COMPAT_HAVE_TASK_UNDERSCORE_STATE"] if modern else []))

    def test_kbuild_uses_target_api_and_export_probes(self):
        kbuild = (ROOT / "Kbuild").read_text()
        for header in re.findall(r"\$\(call resctrl_build_probe,([^,]+),", kbuild):
            self.header(header)
        self.header("upstream/arch/x86/resctrl/intel_aet.c")
        self.header("upstream/UPSTREAM_TAG")
        self.header("upstream/include/resctrl_compat/linux/resctrl_compat_kernfs.h")
        self.header("upstream/fs/kernfs/kernfs-internal.h")
        driver = self.root / "Makefile"
        driver.write_text(f"RESCTRL_BUILD_ROOT := {self.root}\nsrctree := {self.root}\nobjtree := {self.root}\n"
                          f"RESCTRL_MODNAME := fixture_module\n"
                          f"include {ROOT / 'Kbuild'}\nprobe:\n\t@echo '$(ccflags-y)'\n")
        mutex_guards = {"v6": "DEFINE_GUARD(mutex, struct mutex *, mutex_lock(_T), mutex_unlock(_T))\n",
                        "v7": "DEFINE_LOCK_GUARD_1(mutex, struct mutex, mutex_lock(_T->lock), "
                              "mutex_unlock(_T->lock))\n"
                              "DEFINE_LOCK_GUARD_1(mutex_init, struct mutex, mutex_init(_T->lock), /* */)\n"}
        for modern, mutex in ((False, ""), (True, mutex_guards["v6"]), (True, mutex_guards["v7"])):
            self.header("Module.symvers", "tick_nohz_full_mask\nlockdep_assert_cpus_held\n" if modern else "")
            self.header("include/trace/events/sched.h", "TP_ARGS(preempt, prev, next, prev_state)\n" if modern else "TP_ARGS(preempt, prev, next)\n")
            self.header("include/trace/events/task.h",
                        "\tTP_PROTO(struct task_struct *task, "
                        + ("u64" if modern else "unsigned long") + " clone_flags),\n"
                        "\t\t__field(\tu64,\tclone_flags)\n")
            self.header("include/linux/jump_label.h", ("bool" if modern else "void") + " static_key_slow_inc_cpuslocked(struct static_key *key);\n")
            self.header("include/linux/xattr.h", (
                "struct simple_xattr *simple_xattr_set(struct simple_xattr_cache *cache,\n"
                "void simple_xattr_cache_cleanup(struct simple_xattr_cache *cache);\n") if modern else
                "int simple_xattr_set(struct simple_xattrs *xattrs, const char *name,\n")
            self.header("include/linux/sched/isolation.h", "HK_TYPE_TICK\n" if modern else "HK_FLAG_TICK\n")
            self.header("include/linux/sched.h", "\tunsigned int\t\t\t__state;\n" if modern
                        else "#define __set_current_state(state_value)\n\tvolatile long\t\t\tstate;\n")
            self.header("include/linux/rcupdate.h", "DEFINE_LOCK_GUARD_0(rcu, rcu_read_lock(), rcu_read_unlock())\n" if modern else "")
            self.header("include/linux/mutex.h", mutex)
            # Host visibility must not decide the separately selected private API.
            self.header("include/linux/kernfs.h", "" if modern else "void kernfs_show(void);\n")
            self.header("upstream/include/resctrl_compat/linux/resctrl_compat_kernfs.h",
                        "resctrl_compat_kernfs_root_to_node\nresctrl_compat_kernfs_show\n" if modern else "")
            self.header("upstream/fs/kernfs/kernfs-internal.h", "resctrl_compat_kernfs_locks\n" if modern else "")
            result = subprocess.run(["make", "-s", "-f", str(driver), "probe"], text=True,
                                    capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(result.stderr)
            for feature in ("SCHED_SWITCH_PREV_STATE", "TASK_NEWTASK_U64", "STATIC_KEY_INC_RETURNS_BOOL",
                            "HK_TYPE_TICK", "KERNFS_ROOT_TO_NODE", "KERNFS_LOCKS", "KERNFS_SHOW",
                            "RCU_GUARD", "MUTEX_GUARD", "SIMPLE_XATTR_SET_RETURNS_XATTR",
                            "SIMPLE_XATTR_CACHE", "TASK_UNDERSCORE_STATE"):
                self.assertEqual("-DRESCTRL_COMPAT_HAVE_" + feature in result.stdout, modern)
            self.assertEqual("-DRESCTRL_COMPAT_NEED_NOHZ_FULL_MASK" in result.stdout, not modern)
            self.assertEqual("-DRESCTRL_COMPAT_NEED_LOCKDEP_ASSERT_CPUS_HELD" in result.stdout, not modern)
            self.assertIn("-std=gnu11", result.stdout)
            self.assertIn("-DRESCTRL_COMPAT_TRACE_SYSTEM=fixture_module", result.stdout)

    def test_cpumask_backfill_uses_only_old_host_primitives(self):
        source = (ROOT / "compat/kcompat.h").read_text()
        adapter = source[source.index("#ifndef RESCTRL_COMPAT_HAVE_CPUMASK_ANY_ANDNOT_BUT"):
                         source.index("#ifndef RESCTRL_COMPAT_HAVE_RCU_GUARD")]
        self.header("linux/cpumask.h")
        self.compile_run("""#include <assert.h>
#include <stdbool.h>
enum { nr_cpu_ids = 4 };
struct cpumask { unsigned int bits; };
static bool cpumask_test_cpu(int cpu, const struct cpumask *mask)
{ return (mask->bits >> cpu) & 1; }
#define for_each_cpu(cpu, mask) \\
    for ((cpu) = 0; (cpu) < nr_cpu_ids; (cpu)++) if (cpumask_test_cpu(cpu, mask))
""" + adapter + """
int main(void) {
    struct cpumask available = {15}, blocked = {3};
    assert(cpumask_any_andnot_but(&available, &blocked, 2) == 3);
    blocked.bits = 15;
    assert(cpumask_any_andnot_but(&available, &blocked, -1) == nr_cpu_ids);
    return 0;
}
""", "-Wno-sign-compare")

    def test_guard_bindings_unlock_on_normal_and_early_scope_exits(self):
        source = (ROOT / "compat/kcompat.h").read_text()
        adapter = source[source.index("#ifndef RESCTRL_COMPAT_HAVE_RCU_GUARD"):
                         source.index("#include <linux/once.h>")]
        self.header("linux/rcupdate.h")
        self.header("linux/mutex.h", """struct mutex { int held, locks, unlocks; };
    static void mutex_lock(struct mutex *lock)
    { assert(!lock->held); lock->held = 1; lock->locks++; }
    static void mutex_unlock(struct mutex *lock)
    { assert(lock->held); lock->held = 0; lock->unlocks++; }
    """)
        self.header("linux/compiler.h", """#define __maybe_unused __attribute__((unused))
#define CAT_(a, b) a##b
#define CAT(a, b) CAT_(a, b)
#define __UNIQUE_ID(name) CAT(name, __COUNTER__)
""")
        self.compile_run("""#include <assert.h>
    #include <stddef.h>
    static int locked, reads, unlocks;
static void rcu_read_lock(void) { assert(!locked); locked = 1; reads++; }
static void rcu_read_unlock(void) { assert(locked); locked = 0; unlocks++; }
""" + adapter + """
static struct mutex lock;
static int guarded(int early) {
    guard(rcu)();
    guard(mutex)(&lock);
    assert(locked);
    assert(lock.held);
    if (early) return 1;
    return 0;
}
int main(void) {
    assert(guarded(1) == 1);
    assert(!locked && reads == 1 && unlocks == 1);
    assert(guarded(0) == 0);
    assert(!locked && reads == 2 && unlocks == 2);
    assert(!lock.held && lock.locks == 2 && lock.unlocks == 2);
    scoped_guard(mutex, &lock) { assert(lock.held); break; }
    assert(!lock.held && lock.locks == 3 && lock.unlocks == 3);
    return 0;
}
""", "-idirafter", str(ROOT / "compat/include"))


if __name__ == "__main__":
    unittest.main()
