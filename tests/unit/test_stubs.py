#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""The replacements in compat/stubs.c, compiled against mocked kernel APIs.

Static keys: counted per key, as kernel/jump_label.c does. seq_buf: the edges
of lib/seq_buf.c's overflow rules. kernfs xattr helpers: each interface that
Kbuild's probes detect in a fixture <linux/xattr.h> compiles against the
header's own prototypes, behaves as an empty store, and Linux 7.1's interface
fails to compile.
"""
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = (ROOT / "compat/stubs.c").read_text()


def part(start, end):
    return SOURCE[SOURCE.index(start):SOURCE.index(end)]


STATIC_KEYS = part("static bool resctrl_compat_key_get", "/* fs/seq_file.c's single_start(). */")
SEQ_BUF = part("/* lib/seq_buf.c's seq_buf_vprintf()", "/*\n * Always true")
XATTR = part("#ifdef RESCTRL_COMPAT_HAVE_SIMPLE_XATTR_CACHE\n#define", "/* arch/x86/lib/msr.c's")
RENAMES = "".join(f"#define {name} {target}\n" for name, target in re.findall(
    r"^#define (simple_xattrs?_\w+) (resctrl_compat_\w+)$", (ROOT / "compat/prelude.h").read_text(), re.M))

# The prototypes of include/linux/xattr.h, verbatim, for each interface.
XATTR_TYPES = """struct inode;
struct list_head { struct list_head *next, *prev; };
struct simple_xattr { int unused; };
struct simple_xattrs { int unused; };
struct simple_xattr_cache { void *ht; };
struct simple_xattr_limits { int unused; };
"""
XATTR_HEADERS = {
    "v6.1": """static inline void simple_xattrs_init(struct simple_xattrs *xattrs)
{
}
static inline void simple_xattrs_free(struct simple_xattrs *xattrs)
{
}
struct simple_xattr *simple_xattr_alloc(const void *value, size_t size);
int simple_xattr_get(struct simple_xattrs *xattrs, const char *name,
		     void *buffer, size_t size);
int simple_xattr_set(struct simple_xattrs *xattrs, const char *name,
		     const void *value, size_t size, int flags,
		     ssize_t *removed_size);
ssize_t simple_xattr_list(struct inode *inode, struct simple_xattrs *xattrs, char *buffer,
			  size_t size);
""",
    "v6.6": """void simple_xattrs_init(struct simple_xattrs *xattrs);
void simple_xattrs_free(struct simple_xattrs *xattrs, size_t *freed_space);
size_t simple_xattr_space(const char *name, size_t size);
struct simple_xattr *simple_xattr_alloc(const void *value, size_t size);
void simple_xattr_free(struct simple_xattr *xattr);
int simple_xattr_get(struct simple_xattrs *xattrs, const char *name,
		     void *buffer, size_t size);
struct simple_xattr *simple_xattr_set(struct simple_xattrs *xattrs,
				      const char *name, const void *value,
				      size_t size, int flags);
ssize_t simple_xattr_list(struct inode *inode, struct simple_xattrs *xattrs,
			  char *buffer, size_t size);
""",
    "v7.1": """int simple_xattrs_init(struct simple_xattrs *xattrs);
struct simple_xattrs *simple_xattrs_lazy_alloc(struct simple_xattrs **xattrsp,
					       const void *value, int flags);
void simple_xattrs_free(struct simple_xattrs *xattrs, size_t *freed_space);
void simple_xattr_free(struct simple_xattr *xattr);
void simple_xattr_free_rcu(struct simple_xattr *xattr);
int simple_xattr_get(struct simple_xattrs *xattrs, const char *name,
		     void *buffer, size_t size);
struct simple_xattr *simple_xattr_set(struct simple_xattrs *xattrs,
				      const char *name, const void *value,
				      size_t size, int flags);
int simple_xattr_set_limited(struct simple_xattrs *xattrs,
			     struct simple_xattr_limits *limits,
			     const char *name, const void *value,
			     size_t size, int flags);
ssize_t simple_xattr_list(struct inode *inode, struct simple_xattrs *xattrs,
			  char *buffer, size_t size);
""",
    "v7.3": """void simple_xattrs_free(struct simple_xattr_cache *cache, struct list_head *xattrs,
			size_t *freed_space);
void simple_xattr_free(struct simple_xattr *xattr);
void simple_xattr_free_rcu(struct simple_xattr *xattr);
int simple_xattr_get(struct simple_xattr_cache *cache, struct list_head *xattrs,
		     const char *name, void *buffer, size_t size);
struct simple_xattr *simple_xattr_set(struct simple_xattr_cache *cache,
				      struct list_head *xattrs,
				      const char *name, const void *value,
				      size_t size, int flags);
int simple_xattr_set_limited(struct simple_xattr_cache *cache,
			     struct list_head *xattrs,
			     struct simple_xattr_limits *limits,
			     const char *name, const void *value,
			     size_t size, int flags);
ssize_t simple_xattr_list(struct inode *inode, struct list_head *xattrs,
			  char *buffer, size_t size);
void simple_xattr_cache_cleanup(struct simple_xattr_cache *cache);
""",
}
# How kernfs of each interface uses the helpers, plus the empty-store results.
XATTR_CALLS = {
    "v6.1": """
    struct simple_xattrs xattrs;
    ssize_t removed = 7;
    simple_xattrs_init(&xattrs);
    assert(simple_xattr_get(&xattrs, "trusted.a", buffer, sizeof(buffer)) == -ENODATA);
    assert(simple_xattr_set(&xattrs, "trusted.a", "v", 1, 0, NULL) == -EOPNOTSUPP);
    assert(simple_xattr_set(&xattrs, "user.a", "v", 1, 0, &removed) == -EOPNOTSUPP && removed == -1);
    assert(simple_xattr_list(NULL, &xattrs, buffer, sizeof(buffer)) == 0);
    simple_xattrs_free(&xattrs);
""",
    "v6.6": """
    struct simple_xattrs xattrs;
    struct simple_xattr *old;
    size_t freed = 7;
    simple_xattrs_init(&xattrs);
    assert(simple_xattr_get(&xattrs, "trusted.a", buffer, sizeof(buffer)) == -ENODATA);
    old = simple_xattr_set(&xattrs, "trusted.a", "v", 1, 0);
    assert(IS_ERR(old) && PTR_ERR(old) == -EOPNOTSUPP);
    old = simple_xattr_set(&xattrs, "trusted.a", NULL, 0, 0);
    assert(IS_ERR(old) && PTR_ERR(old) == -EOPNOTSUPP);
    simple_xattr_free(NULL);
    assert(simple_xattr_list(NULL, &xattrs, buffer, sizeof(buffer)) == 0);
    simple_xattrs_free(&xattrs, &freed);
    assert(freed == 0);
    simple_xattrs_free(&xattrs, NULL);
""",
    "v7.3": """
    struct simple_xattr_cache cache = { 0 };
    struct simple_xattr_limits limits;
    struct list_head xattrs = { &xattrs, &xattrs };
    struct simple_xattr *old;
    size_t freed = 7;
    assert(simple_xattr_get(&cache, &xattrs, "trusted.a", buffer, sizeof(buffer)) == -ENODATA);
    old = simple_xattr_set(&cache, &xattrs, "trusted.a", "v", 1, 0);
    assert(IS_ERR(old) && PTR_ERR(old) == -EOPNOTSUPP);
    assert(simple_xattr_set_limited(&cache, &xattrs, &limits, "user.a", "v", 1, 0) == -EOPNOTSUPP);
    simple_xattr_free_rcu(NULL);
    simple_xattr_free(NULL);
    assert(simple_xattr_list(NULL, &xattrs, buffer, sizeof(buffer)) == 0);
    simple_xattrs_free(&cache, &xattrs, &freed);
    assert(freed == 0);
    simple_xattrs_free(&cache, &xattrs, NULL);
    simple_xattr_cache_cleanup(&cache);
""",
}


class StubTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="resctrl-build-stubs-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def compile(self, code, *flags):
        binary = self.root / "test"
        result = subprocess.run(
            [*shlex.split(os.environ.get("CC", "cc")), "-std=gnu11", "-Wall", "-Wextra",
             "-Werror", "-Wno-unused-parameter", "-Wmissing-prototypes", *flags,
             "-x", "c", "-", "-o", str(binary)],
            input=code, text=True, capture_output=True, timeout=30)
        return binary, result

    def compile_run(self, code, *flags):
        binary, result = self.compile(code, *flags)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = subprocess.run([str(binary)], text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def probe_flags(self, xattr_header):
        """The defines Kbuild derives from a target with this <linux/xattr.h>."""
        kbuild = (ROOT / "Kbuild").read_text()
        for header in re.findall(r"\$\(call resctrl_build_probe,([^,]+),", kbuild):
            (self.root / header).parent.mkdir(parents=True, exist_ok=True)
            (self.root / header).write_text("")
        (self.root / "include/linux/xattr.h").write_text(xattr_header)
        for name in ("Module.symvers", "upstream/UPSTREAM_TAG",
                     "upstream/include/resctrl_compat/linux/resctrl_compat_kernfs.h",
                     "upstream/fs/kernfs/kernfs-internal.h"):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text("")
        driver = self.root / "Makefile"
        driver.write_text(f"RESCTRL_BUILD_ROOT := {self.root}\nsrctree := {self.root}\n"
                          f"objtree := {self.root}\nRESCTRL_MODNAME := fixture_module\n"
                          f"include {ROOT / 'Kbuild'}\nprobe:\n\t@echo '$(ccflags-y)'\n")
        result = subprocess.run(["make", "-s", "-f", str(driver), "probe"], text=True,
                                capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        return re.findall(r"-DRESCTRL_COMPAT_HAVE_SIMPLE_XATTR_\w+", result.stdout)

    def xattr_program(self, version, calls):
        return f"""#include <assert.h>
#include <errno.h>
#include <stddef.h>
#include <sys/types.h>
static int warnings;
#define WARN_ON_ONCE(condition) ((condition) ? (warnings++, 1) : 0)
#define ERR_PTR(error) ((void *)(long)(error))
#define PTR_ERR(pointer) ((long)(pointer))
#define IS_ERR(pointer) ((unsigned long)(pointer) >= (unsigned long)-4095)
{RENAMES}{XATTR_TYPES}{XATTR_HEADERS[version]}{XATTR}
int main(void)
{{
    char buffer[16] __attribute__((unused));
{calls}
    assert(!warnings);
    return 0;
}}
"""

    def test_every_xattr_interface_compiles_against_its_own_prototypes(self):
        expected = {"v6.1": [],
                    "v6.6": ["-DRESCTRL_COMPAT_HAVE_SIMPLE_XATTR_SET_RETURNS_XATTR"],
                    "v7.3": ["-DRESCTRL_COMPAT_HAVE_SIMPLE_XATTR_SET_RETURNS_XATTR",
                             "-DRESCTRL_COMPAT_HAVE_SIMPLE_XATTR_CACHE"]}
        for version, calls in XATTR_CALLS.items():
            with self.subTest(version=version):
                flags = self.probe_flags(XATTR_HEADERS[version])
                self.assertEqual(flags, expected[version])
                self.compile_run(self.xattr_program(version, calls), *flags)

    def test_an_unsupported_xattr_interface_fails_to_compile(self):
        flags = self.probe_flags(XATTR_HEADERS["v7.1"])
        _, result = self.compile(self.xattr_program("v7.1", ""), *flags)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("conflicting types", result.stderr)

    def test_xattr_helpers_that_free_warn_only_for_an_attribute(self):
        flags = self.probe_flags(XATTR_HEADERS["v7.3"])
        program = self.xattr_program("v7.3", """
    struct simple_xattr xattr;
    simple_xattr_free(&xattr);
    simple_xattr_free_rcu(&xattr);
    assert(warnings == 2);
    warnings = 0;
""")
        self.compile_run(program, *flags)

    def test_static_keys_count_references_per_key(self):
        self.assertIn("static DEFINE_MUTEX(resctrl_compat_key_mutex);\n\n" + STATIC_KEYS[:11], SOURCE)
        for modern in (False, True):
            with self.subTest(modern=modern):
                self.compile_run("""#include <assert.h>
#include <limits.h>
#include <stdbool.h>
typedef struct { int counter; } atomic_t;
#define atomic_read(v) ((v)->counter)
#define atomic_inc(v) ((v)->counter++)
#define atomic_dec(v) ((v)->counter--)
struct mutex { int held; };
#define DEFINE_MUTEX(name) struct mutex name
static void mutex_lock(struct mutex *m) { assert(!m->held); m->held = 1; }
static void mutex_unlock(struct mutex *m) { assert(m->held); m->held = 0; }
static int warnings;
#define WARN_ON_ONCE(condition) ((condition) ? (warnings++, 1) : 0)
struct static_key { atomic_t enabled; int enables, disables; };
static struct mutex resctrl_compat_key_mutex;
#ifdef RESCTRL_COMPAT_HAVE_STATIC_KEY_INC_RETURNS_BOOL
bool resctrl_compat_static_key_slow_inc_cpuslocked(struct static_key *key);
#else
void resctrl_compat_static_key_slow_inc_cpuslocked(struct static_key *key);
#endif
void resctrl_compat_static_key_slow_dec_cpuslocked(struct static_key *key);
/* kernel/jump_label.c: only 0 -> 1 and 1 -> 0 flip the branch. */
static void static_key_enable_cpuslocked(struct static_key *key)
{
    assert(resctrl_compat_key_mutex.held && key->enabled.counter == 0);
    key->enabled.counter = 1;
    key->enables++;
}
static void static_key_disable_cpuslocked(struct static_key *key)
{
    assert(resctrl_compat_key_mutex.held && key->enabled.counter == 1);
    key->enabled.counter = 0;
    key->disables++;
}
""" + STATIC_KEYS + """
#ifdef RESCTRL_COMPAT_HAVE_STATIC_KEY_INC_RETURNS_BOOL
#define INC(key, ok) assert(resctrl_compat_static_key_slow_inc_cpuslocked(key) == (ok))
#else
#define INC(key, ok) resctrl_compat_static_key_slow_inc_cpuslocked(key)
#endif
#define DEC(key) resctrl_compat_static_key_slow_dec_cpuslocked(key)
int main(void)
{
    struct static_key a = { { 0 }, 0, 0 }, b = { { 0 }, 0, 0 };

    INC(&a, true);
    INC(&a, true);
    INC(&b, true);
    assert(a.enabled.counter == 2 && a.enables == 1);
    assert(b.enabled.counter == 1 && b.enables == 1);
    DEC(&b);
    assert(b.enabled.counter == 0 && b.disables == 1);
    assert(a.enabled.counter == 2 && a.disables == 0);
    DEC(&a);
    assert(a.enabled.counter == 1 && a.disables == 0);
    DEC(&a);
    assert(a.enabled.counter == 0 && a.disables == 1);
    assert(!warnings);

    /* The kernel warns and changes nothing on underflow or overflow. */
    DEC(&a);
    assert(a.enabled.counter == 0 && a.disables == 1 && warnings == 1);
    a.enabled.counter = INT_MAX;
    INC(&a, false);
    assert(a.enabled.counter == INT_MAX && warnings == 2);
    a.enabled.counter = -1;
    INC(&a, false);
    DEC(&a);
    assert(a.enabled.counter == -1 && warnings == 4);
    assert(!resctrl_compat_key_mutex.held);
    return 0;
}
""", *(["-DRESCTRL_COMPAT_HAVE_STATIC_KEY_INC_RETURNS_BOOL"] if modern else []))

    def test_seq_buf_matches_the_kernels_overflow_rules(self):
        self.compile_run("""#include <assert.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
struct seq_buf { char *buffer; size_t size; size_t len; };
static void seq_buf_set_overflow(struct seq_buf *s) { s->len = s->size + 1; }
static int warnings;
#define WARN_ON(condition) ((condition) ? (warnings++, 1) : 0)
int resctrl_compat_seq_buf_vprintf(struct seq_buf *s, const char *fmt, va_list args);
int resctrl_compat_seq_buf_puts(struct seq_buf *s, const char *str);
""" + SEQ_BUF + """
static int printf_to(struct seq_buf *s, const char *fmt, ...)
{
    va_list args;
    int ret;

    va_start(args, fmt);
    ret = resctrl_compat_seq_buf_vprintf(s, fmt, args);
    va_end(args);
    return ret;
}

int main(void)
{
    static const char text[] = "abcdefghij";
    char memory[16];

    for (size_t size = 1; size <= 8; size++)
        for (size_t start = 0; start <= size + 1; start++)
            for (size_t n = 0; n <= 9; n++)
                for (int puts = 0; puts <= 1; puts++) {
                    char string[16];
                    struct seq_buf s = { memory, size, start };
                    int ret;

                    memset(memory, '#', sizeof(memory));
                    memcpy(string, text, n);
                    string[n] = 0;
                    ret = puts ? resctrl_compat_seq_buf_puts(&s, string) :
                                 printf_to(&s, "%s", string);
                    /* vprintf needs room for the NUL past the text; puts too. */
                    if (start < size && start + n < size) {
                        assert(ret == 0 && s.len == start + n);
                        assert(!memcmp(memory + start, string, n + 1));
                    } else {
                        assert(ret == -1 && s.len == size + 1);
                    }
                    /* Nothing is written past the buffer. */
                    for (size_t i = size; i < sizeof(memory); i++)
                        assert(memory[i] == '#');
                    if (puts && !(start + n < size))
                        for (size_t i = 0; i < size; i++)
                            assert(memory[i] == '#');
                }
    assert(!warnings);

    /* A zero-size buffer warns, as in the kernel, and overflows. */
    struct seq_buf empty = { memory, 0, 0 };
    assert(resctrl_compat_seq_buf_puts(&empty, "") == -1 && warnings == 1);
    assert(printf_to(&empty, "") == -1 && warnings == 2);
    return 0;
}
""", "-DRESCTRL_COMPAT_NEED_SEQ_BUF_PUTS")


if __name__ == "__main__":
    unittest.main()
