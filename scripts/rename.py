#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Mechanical renames applied to every vendored upstream file (spike version)."""
import os
import pathlib
import re
import sys

INCLUDES = {
    "<linux/resctrl.h>": "<resctrl_compat/linux/resctrl.h>",
    "<linux/resctrl_types.h>": "<resctrl_compat/linux/resctrl_types.h>",
    "<asm/resctrl.h>": "<resctrl_compat/asm/resctrl.h>",
    "<linux/kernfs.h>": "<resctrl_compat/linux/resctrl_compat_kernfs.h>",
}

# Include guards must differ from the kernel's, or whichever header is seen
# first silently suppresses the other.
GUARDS = {
    "_RESCTRL_H": "_RESCTRL_COMPAT_RESCTRL_H",
    "__LINUX_RESCTRL_TYPES_H": "__RESCTRL_COMPAT_RESCTRL_TYPES_H",
    "_ASM_X86_RESCTRL_H": "_RESCTRL_COMPAT_ASM_X86_RESCTRL_H",
    "__LINUX_KERNFS_H": "__RESCTRL_COMPAT_KERNFS_H",
}

CONFIGS = [
    "ARCH_HAS_CPU_RESCTRL",
    "KERNFS",
    "PROC_CPU_RESCTRL",
    "RESCTRL_FS",
    "RESCTRL_FS_PSEUDO_LOCK",
    "RESCTRL_RMID_DEPENDS_ON_CLOSID",
    "X86_CPU_RESCTRL",
    "X86_CPU_RESCTRL_INTEL_AET",
]

# Non-exported kernel helpers called by the vendored code, redirected to compat/.
REDIRECTS = {
    "security_kernfs_init_security": "resctrl_compat_security_kernfs_init_security",
}


def rename(text: str, path: str) -> str:
    if "kernfs" in path and os.environ.get("RESCTRL_BUILD_KERNFS_PRE_RCU_PARENT") == "1":
        # v6.15 renamed kernfs_node::parent to __parent; upstream resctrl uses it.
        if path.endswith("kernfs.h"):
            text = re.sub(r"(\n\tstruct kernfs_node\s+\*)parent;", r"\1__parent;", text, count=1)
        text = re.sub(r"->parent\b", "->__parent", text)
    for old, new in INCLUDES.items():
        text = text.replace(old, new)
    for old, new in GUARDS.items():
        text = re.sub(rf"\b{re.escape(old)}\b", new, text)
    for name in CONFIGS:
        text = re.sub(rf"\bCONFIG_{name}\b", f"RESCTRL_COMPAT_CONFIG_{name}", text)
    for old, new in REDIRECTS.items():
        text = re.sub(rf"\b{old}\b", new, text)
    if "kernfs" in path:
        # Slab cache names are global: name them after the module, as KBUILD_MODNAME
        # does the log prefix. The kernel's kernfs keeps its own.
        text = re.sub(r'\bkmem_cache_create\("kernfs_', 'kmem_cache_create(KBUILD_MODNAME "_kernfs_', text)
    text = re.sub(r"\bpr_cont_kernfs_", "resctrl_compat_pr_cont_kernfs_", text)
    text = re.sub(r"\b(__)?kernfs_", r"\1resctrl_compat_kernfs_", text)
    text = re.sub(r"\bKERNFS_", "RESCTRL_COMPAT_KERNFS_", text)
    # The kernel's resctrl keeps its trace system; Kbuild defines the module's.
    text = re.sub(r"(#define\s+TRACE_SYSTEM\s+)resctrl\b", r"\1RESCTRL_COMPAT_TRACE_SYSTEM", text)
    # Log lines must not look like the built-in resctrl's.
    text = re.sub(r'(#define\s+pr_fmt\(fmt\)\s+)"resctrl: "', r'\1KBUILD_MODNAME ": "', text)
    # Initcalls become plain functions; see compat/prelude.h.
    text = re.sub(r"^late_initcall\(", "resctrl_compat_late_initcall(", text, flags=re.M)
    text = re.sub(r"^__exitcall\(", "resctrl_compat_exitcall(", text, flags=re.M)
    text = re.sub(r"^__setup\(", "resctrl_compat_setup(", text, flags=re.M)
    # set_rdt_options() strsep()s its argument. Built-in initcalls run before
    # mark_rodata_ro(), but a module's .rodata is read-only before its init,
    # so a literal argument (the SKYLAKE_X quirk) faults.
    text = re.sub(r'\bset_rdt_options\(("[^"]*")\)',
                  r"({ char __resctrl_compat_opts[] = \1; set_rdt_options(__resctrl_compat_opts); })",
                  text)
    if "kernfs" in path:
        # A failed cache allocation must fail the module load, not panic.
        text = re.sub(r"\bSLAB_PANIC\b", "0", text)
        # Nor may a failed lock allocation oops in kernfs_mutex_init().
        text = re.sub(r"\bWARN_ON\(!resctrl_compat_kernfs_locks\);",
                      "if (!resctrl_compat_kernfs_locks)\n\t\treturn;", text)
    # Copied code is private, including its namespaced AET callbacks.
    text = re.sub(r'^EXPORT_SYMBOL\w*\(\w+(?:,\s*"?\w+"?)?\);\n',
                  "", text, flags=re.M)
    return text


def main() -> int:
    for arg in sys.argv[1:]:
        path = pathlib.Path(arg)
        # Not the locale: Python 3.6 under LC_ALL=C would decode as ASCII.
        text = path.read_text(encoding="utf-8", errors="surrogateescape")
        path.write_text(rename(text, str(path)), encoding="utf-8", errors="surrogateescape")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
