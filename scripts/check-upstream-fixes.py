#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Report upstream security fixes for the copied resctrl and PMT files.

Usage: check-upstream-fixes.py --vulns <vulns.git clone> --linux <linux git dir>
           [--rev <LINUX_REV>] [--to <ref>] [--manifest <file>]

1. Selects the Linux kernel CNA's CVE records (cve/published/*/CVE-*.json)
   whose programFiles name a resctrl or PMT entry of scripts/manifest.txt
   (kernfs comes from the distribution's kernel, not from LINUX_REV), and
   reports whether each fix is in --rev (default: LINUX_REV of the Makefile).
2. Lists the commits in <rev>..<to> (default HEAD) on those paths whose
   message carries a Fixes: or a Cc: stable trailer.

Needs no network: update both clones first, and use a full (not shallow)
Linux clone. Exit status: 0 when every record is fixed or does not affect
the revision, 1 when one is open or can't be decided, 2 on bad input or a git
failure. The commit list is advice and doesn't change status 0 or 1.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SHA = re.compile(r"[0-9a-f]{40}")
TRAILER = re.compile(r"^(Fixes:|Cc:.*\bstable@)", re.IGNORECASE | re.MULTILINE)


class BadInput(Exception):
    """An invocation or git error; the message is the diagnostic."""


def is_copied_path(path):
    kernfs = path.startswith("fs/kernfs/") or path == "include/linux/kernfs.h"
    return not kernfs


def manifest_paths(manifest):
    paths = []
    for line in Path(manifest).read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            path = line.split()[0]
            if is_copied_path(path):
                paths.append(path)
    if not paths:
        raise BadInput(f"{manifest}: no resctrl or PMT paths (kernfs paths don't count)")
    return paths


def default_rev():
    match = re.search(r"^LINUX_REV\s*\?=\s*(\S+)", (ROOT / "Makefile").read_text(), re.MULTILINE)
    if not match:
        raise BadInput("LINUX_REV not found in the Makefile; use --rev")
    return match.group(1)


def git(linux, *args):
    return subprocess.run(["git", "-C", linux, *args], capture_output=True, text=True)


def resolve(linux, ref):
    result = git(linux, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
    if result.returncode:
        raise BadInput(f"{ref}: not a commit in {linux}")
    return result.stdout.strip()


def require_full_clone(linux):
    result = git(linux, "rev-parse", "--is-shallow-repository")
    if result.returncode:
        raise BadInput(f"{linux}: not a git checkout: {result.stderr.strip()}")
    if result.stdout.strip() != "false":
        raise BadInput(f"{linux}: shallow clone; fetch the full history (git fetch --unshallow)")


def known(linux, sha):
    return git(linux, "cat-file", "-e", f"{sha}^{{commit}}").returncode == 0


def is_ancestor(linux, sha, rev):
    result = git(linux, "merge-base", "--is-ancestor", sha, rev)
    if result.returncode not in (0, 1):
        raise BadInput(f"git merge-base {sha[:12]} {rev[:12]} failed: {result.stderr.strip()}")
    return result.returncode == 0


def parse_version(text):
    match = re.fullmatch(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?", text)
    return tuple(int(g or 0) for g in match.groups()) if match else None


def interval(entry):
    """(lowest version, test of the highest) of a record's version entry, or None."""
    low = parse_version(entry.get("version", ""))
    if low is None:
        return None
    if "lessThan" in entry:
        high = parse_version(entry["lessThan"])
        return None if high is None else (low, lambda k: k < high)
    if "lessThanOrEqual" in entry:
        limit = entry["lessThanOrEqual"]
        if limit == "*":
            return low, lambda k: True
        series = re.fullmatch(r"(\d+)\.(\d+)\.\*", limit)
        if series:
            wanted = (int(series[1]), int(series[2]))
            return low, lambda k: k[:2] == wanted
        high = parse_version(limit)
        return None if high is None else (low, lambda k: k <= high)
    return low, None


def status_by_version(entries, tag):
    """Fallback for records whose commits aren't in the clone: match the tag against the intervals."""
    key = parse_version(tag.lstrip("v"))
    if key is None:
        return "unknown"
    fixed, affected, introduced = [], [], []
    for affected_entry in entries:
        for entry in affected_entry.get("versions", []):
            if entry.get("versionType") == "git":
                continue
            span = interval(entry)
            if span is None or entry.get("status") not in ("affected", "unaffected"):
                return "unknown"
            low, test = span
            if test is None:
                if entry["status"] == "affected":
                    introduced.append(low)
                continue
            if low <= key and test(key):
                (fixed if entry["status"] == "unaffected" else affected).append(low)
    if fixed and affected:
        return "unknown"
    if fixed:
        return "not affected (by version)" if (0, 0, 0) in fixed else "fixed (by version)"
    if affected or any(low <= key for low in introduced):
        return "open"
    return "unknown"


def ranges(entries):
    """Fix commits by introducing commit; stable backports add fixes under the same introduction."""
    groups = {}
    for affected in entries:
        for entry in affected.get("versions", []):
            if entry.get("versionType") == "git" and SHA.fullmatch(entry.get("version", "")):
                fixes = groups.setdefault(entry["version"], set())
                if SHA.fullmatch(entry.get("lessThan", "")):
                    fixes.add(entry["lessThan"])
    return groups


def status(linux, rev, entries):
    states = {status_entry(linux, rev, entry) for entry in entries}
    for state in ("open", "unknown", "fixed", "fixed (by version)",
                  "not affected", "not affected (by version)"):
        if state in states:
            return state
    return "unknown"


def status_entry(linux, rev, entry):
    entries = [entry]
    states = set()
    for intro, fixes in ranges(entries).items():
        if known(linux, intro):
            if not is_ancestor(linux, intro, rev):
                states.add("not affected")
            elif any(known(linux, f) and is_ancestor(linux, f, rev) for f in fixes):
                states.add("fixed")
            else:
                states.add("open")
        elif any(known(linux, f) for f in fixes):
            states.add("unknown")
    for state in ("open", "unknown", "fixed", "not affected"):
        if state in states:
            return state
    exact = git(linux, "describe", "--exact-match", "--tags", rev)
    return status_by_version(entries, exact.stdout.strip()) if exact.returncode == 0 else "unknown"


def cna_records(vulns, paths):
    wanted = set(paths)
    records = sorted(Path(vulns).glob("cve/published/*/CVE-*.json"))
    if not records:
        raise BadInput(f"{vulns}: no cve/published/*/CVE-*.json records")
    hits = []
    for record in records:
        rec = json.loads(record.read_text())
        cna = rec["containers"]["cna"]
        entries = [a for a in cna.get("affected", []) if wanted & set(a.get("programFiles", []))]
        if entries:
            files = sorted({f for a in entries for f in a["programFiles"]} & wanted)
            hits.append((rec["cveMetadata"]["cveId"], files, cna.get("title", ""), entries))
    return len(records), hits


def pending_fixes(linux, rev, to, paths):
    result = git(linux, "log", "--format=%H%x1f%s%x1f%B%x1e", f"{rev}..{to}", "--", *paths)
    if result.returncode:
        raise BadInput(f"git log {rev[:12]}..{to[:12]} failed: {result.stderr.strip()}")
    found = []
    for entry in result.stdout.split("\x1e"):
        if entry.strip():
            sha, subject, body = entry.strip("\n").split("\x1f", 2)
            if TRAILER.search(body):
                found.append((sha, subject))
    return found


def run(args):
    require_full_clone(args.linux)
    rev_name = args.rev or default_rev()
    rev = resolve(args.linux, rev_name)
    to = resolve(args.linux, args.to)
    paths = manifest_paths(args.manifest)
    total, hits = cna_records(args.vulns, paths)
    fixes = pending_fixes(args.linux, rev, to, paths)

    print(f"LINUX_REV {rev_name} ({rev}); {total} CNA records read\n")
    print(f"{len(hits)} records name the copied resctrl and PMT files.\n")
    print(f"| CVE | Files | Status at {rev_name} | Title |")
    print("|---|---|---|---|")
    open_or_unknown = 0
    for cve, files, title, entries in hits:
        result = status(args.linux, rev, entries)
        open_or_unknown += result in ("open", "unknown")
        print(f"| {cve} | {', '.join(files)} | {result} | {title} |")

    print(f"\n{len(fixes)} commits in {rev_name}..{args.to} on these paths carry Fixes: or Cc: stable.\n")
    for sha, subject in fixes:
        print(f"- {sha[:12]} {subject}")
    return 1 if open_or_unknown else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--vulns", required=True, help="clone of the kernel CNA's vulns.git")
    parser.add_argument("--linux", required=True, help="full Linux git checkout")
    parser.add_argument("--rev", help="revision in use (default: LINUX_REV of the Makefile)")
    parser.add_argument("--to", default="HEAD", help="newest commit to list fixes up to")
    parser.add_argument("--manifest", default=str(ROOT / "scripts/manifest.txt"))
    try:
        return run(parser.parse_args(argv))
    except (BadInput, OSError, json.JSONDecodeError) as error:
        print(f"check-upstream-fixes.py: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
