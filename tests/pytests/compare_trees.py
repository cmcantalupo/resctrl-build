#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
from __future__ import annotations

import argparse
import fnmatch
import pathlib

from common import load_json


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare the normalized trees of the kernel's resctrl and the module")
    parser.add_argument("reference", type=pathlib.Path)
    parser.add_argument("candidate", type=pathlib.Path)
    parser.add_argument("--allow-extra", action="append", default=[], metavar="GLOB",
                        help="allow candidate-only entries matching GLOB ('*' matches '/')")
    args = parser.parse_args()

    reference = load_json(args.reference)["entries"]
    candidate = load_json(args.candidate)["entries"]
    failed = False
    allowed = 0

    for path in sorted(reference.keys() - candidate.keys()):
        print(f"MISSING: {path}")
        failed = True
    for path in sorted(candidate.keys() - reference.keys()):
        if any(fnmatch.fnmatchcase(path, glob) for glob in args.allow_extra):
            print(f"EXTRA: {path} (allowed)")
            allowed += 1
        else:
            print(f"EXTRA: {path}")
            failed = True

    for path in sorted(reference.keys() & candidate.keys()):
        expected = reference[path]
        actual = candidate[path]
        for key in ("type", "mode"):
            if expected.get(key) != actual.get(key):
                print(f"MISMATCH: {path}: {key}: "
                      f"resctrl={expected.get(key)!r} module={actual.get(key)!r}")
                failed = True
        if "value" in expected and expected.get("value") != actual.get("value"):
            print(f"MISMATCH: {path}: value: "
                  f"resctrl={expected.get('value')!r} module={actual.get('value')!r}")
            failed = True

    if failed:
        return 1
    print(f"PASS: {len(reference)} entries match"
          + (f", {allowed} allowed extra" if allowed else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
