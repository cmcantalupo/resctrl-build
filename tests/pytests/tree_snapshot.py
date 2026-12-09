#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
from __future__ import annotations

import argparse
import pathlib
import re
import stat

from common import TestFailure, dump_json, read_text, require_dir

VOLATILE_NAMES = {
    "tasks", "cpus", "cpus_list", "last_cmd_status",
    "llc_occupancy", "mbm_local_bytes", "mbm_total_bytes",
    "core_energy", "activity", "stalls_llc_hit", "c1_residency",
    "unhalted_core_cycles", "stalls_llc_miss", "auto_c6_residency",
    "unhalted_ref_cycles", "uops_retired",
}
STABLE_NAMES = {
    "num_closids", "num_rmids", "cbm_mask", "min_cbm_bits",
    "shareable_bits", "sparse_masks", "bandwidth_gran", "min_bandwidth",
    "delay_linear", "thread_throttle_mode", "mon_features",
}
MON_DOMAIN_RE = re.compile(r"mon_(?:L3|PERF_PKG)_\d+$")


def classify(path: pathlib.Path) -> str:
    mode = path.lstat().st_mode
    if stat.S_ISDIR(mode):
        return "dir"
    if stat.S_ISREG(mode):
        return "file"
    if stat.S_ISLNK(mode):
        return "symlink"
    return "other"


def snapshot(root: pathlib.Path, read_values: bool) -> dict[str, object]:
    require_dir(root, "filesystem root")
    entries: dict[str, dict[str, object]] = {}
    for path in sorted([root, *root.rglob("*")]):
        relative = "." if path == root else path.relative_to(root).as_posix()
        path_type = classify(path)
        entry: dict[str, object] = {
            "type": path_type,
            "mode": stat.S_IMODE(path.lstat().st_mode),
        }
        if path_type == "symlink":
            entry["target"] = path.readlink().as_posix()
        elif path_type == "file":
            name = path.name
            if name in VOLATILE_NAMES or MON_DOMAIN_RE.match(path.parent.name):
                entry["value_class"] = "volatile"
            elif read_values and name in STABLE_NAMES:
                try:
                    entry["value"] = read_text(path)
                except TestFailure as error:
                    entry["read_error"] = str(error)
        entries[relative] = entry
    return {"root": str(root), "entries": entries}


def main() -> int:
    parser = argparse.ArgumentParser(description="Capture a normalized resctrl tree")
    parser.add_argument("root", type=pathlib.Path)
    parser.add_argument("output", type=pathlib.Path)
    parser.add_argument("--read-stable-values", action="store_true")
    args = parser.parse_args()
    dump_json(args.output, snapshot(args.root.resolve(), args.read_stable_values))
    print(f"captured {args.root} in {args.output}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except TestFailure as error:
        raise SystemExit(f"FAIL: {error}")
