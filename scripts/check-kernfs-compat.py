#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Require review when copied resctrl outgrows the private kernfs's stubs.

Run on the final synced tree. Check only the stubs' caller assumptions, never
rewrite code or attempt to validate Linux's visibility/feature algorithms:
- on old kernfs, only the two known BMEC blocks call the Intel-only
  kernfs_show stub;
- outside kernfs, nothing creates an empty directory, whose inode needs
  make_empty_dir_inode(), which compat/stubs.c does not implement.
"""
from pathlib import Path
import re
import sys

API = "resctrl_compat_kernfs_show"
EMPTY_DIR = "resctrl_compat_kernfs_create_empty_dir"
HEADER = Path("include/resctrl_compat/linux/resctrl_compat_kernfs.h")
# Preserve quoted strings/chars while ignoring comments and whitespace.
TOKEN = re.compile(r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"|'
                   r"'(?:\\.|[^'\\])*'|\w+|[^\s]", re.S)


def tokens(text):
    return [token for token in TOKEN.findall(text.replace("\\\n", ""))
            if not token.startswith(("/*", "//"))]


def read(path):
    # Not the locale: Python 3.6 under LC_ALL=C would decode as ASCII.
    return path.read_text(encoding="utf-8", errors="surrogateescape")


def check(root):
    # Real private API: no stub or restricted-caller assumption.
    native = API in tokens(read(root / HEADER))
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if path.suffix not in (".c", ".h") or relative.parts[:2] == ("fs", "kernfs"):
            continue
        source = tokens(read(path))
        if EMPTY_DIR in source and relative != HEADER:
            raise ValueError(f"{relative}: {EMPTY_DIR} needs make_empty_dir_inode(), "
                             "which compat/stubs.c does not implement")
        if native or API not in source:
            continue
        if relative == Path("fs/resctrl/rdtgroup.c"):
            # Deliberately narrow, not a C parser. Unknown shapes require review.
            starts = [i for i in range(len(source) - 2)
                      if source[i:i + 3] == ["void", "resctrl_bmec_files_show", "("]]
            if len(starts) != 1:
                raise ValueError(f"{relative}: BMEC visibility helper changed")
            opening = source.index("{", starts[0])
            if ";" in source[starts[0]:opening]:
                raise ValueError(f"{relative}: BMEC definition not found")
            depth = 0
            for end in range(opening, len(source)):
                depth += (source[end] == "{") - (source[end] == "}")
                if not depth:
                    break
            else:
                raise ValueError(f"{relative}: unterminated BMEC helper")
            helper = " ".join(source[opening:end + 1])
            for name in ("mbm_total_bytes_config", "mbm_local_bytes_config"):
                block = " ".join(tokens(f'''
                    kn_config = resctrl_compat_kernfs_find_and_get(l3_mon_kn, "{name}");
                    if (kn_config) {{
                        {API}(kn_config, show);
                        resctrl_compat_kernfs_put(kn_config);
                    }}
                '''))
                if helper.count(block) != 1:
                    raise ValueError(f"{relative}: guarded {name} visibility changed")
                helper = helper.replace(block, "", 1)
            source = source[:opening] + tokens(helper) + source[end + 1:]
        if API in source:
            raise ValueError(f"{relative}: unreviewed {API} use")


if __name__ == "__main__":
    try:
        check(Path(sys.argv[1]))
    except (OSError, ValueError) as error:
        sys.exit(f"kernfs compatibility: {error}; review the compat stub before syncing")
