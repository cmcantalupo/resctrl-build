#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Tests of scripts/check-upstream-fixes.py with fixture CNA records and a fixture repository."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("check_upstream_fixes", ROOT / "scripts/check-upstream-fixes.py")
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)

MANIFEST = """# <path in linux tree>  <path under upstream/>
fs/resctrl/rdtgroup.c   fs/resctrl/rdtgroup.c
fs/resctrl/monitor.c    fs/resctrl/monitor.c
include/linux/intel_vsec.h   ../compat/include/linux/intel_vsec.h
fs/kernfs/dir.c         fs/kernfs/dir.c
include/linux/kernfs.h  include/resctrl_compat/linux/resctrl_compat_kernfs.h
"""
UNKNOWN_SHA = "a" * 40


def environment():
    return dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.invalid",
                GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.invalid")


def record(cve, files, git_entries=(), semver_entries=(), title="a title", other=()):
    versions = [dict(e, versionType="git", status="affected") for e in git_entries]
    versions += list(semver_entries)
    affected = [{"programFiles": list(files), "versions": versions}]
    affected += [{"programFiles": [path], "versions": other_versions} for path, other_versions in other]
    return {"cveMetadata": {"cveId": cve}, "containers": {"cna": {"title": title, "affected": affected}}}


class CheckUpstreamFixesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="upstream fixes ")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.linux = self.tmp / "linux"
        self.linux.mkdir()
        self.git("init", "-q", "-b", "master")
        self.sha = {}
        self.commit("base", "fs/resctrl/rdtgroup.c", tag="v1.0")
        self.commit("introduce bug", "fs/resctrl/rdtgroup.c", name="intro")
        self.commit("fix bug\n\nFixes: introduce bug\nCc: stable@vger.kernel.org", "fs/resctrl/rdtgroup.c",
                    name="fix", tag="v1.1")
        self.commit("later fix\n\nFixes: something", "fs/resctrl/monitor.c", name="later")
        self.commit("no trailer", "fs/resctrl/monitor.c")
        self.commit("other path\n\nFixes: x", "drivers/other.c")
        self.commit("kernfs fix\n\nFixes: y", "fs/kernfs/dir.c")
        self.vulns = self.tmp / "vulns"
        self.manifest = self.tmp / "manifest.txt"
        self.manifest.write_text(MANIFEST)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.linux), *args], check=True, capture_output=True,
                              text=True, env=environment()).stdout.strip()

    def commit(self, message, path, name=None, tag=None):
        target = self.linux / path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a") as f:
            f.write(message + "\n")
        self.git("add", path)
        self.git("commit", "-q", "-m", message)
        if name:
            self.sha[name] = self.git("rev-parse", "HEAD")
        if tag:
            self.git("tag", tag)

    def add_record(self, rec):
        directory = self.vulns / "cve/published/2026"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"{rec['cveMetadata']['cveId']}.json").write_text(json.dumps(rec))

    def run_tool(self, rev, to="HEAD"):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = tool.main(["--vulns", str(self.vulns), "--linux", str(self.linux), "--rev", rev,
                              "--to", to, "--manifest", str(self.manifest)])
        return code, out.getvalue()

    def test_fix_in_rev_is_fixed_and_otherwise_open(self):
        self.add_record(record("CVE-2026-0001", ["fs/resctrl/rdtgroup.c"],
                               [{"version": self.sha["intro"], "lessThan": self.sha["fix"]}]))
        code, report = self.run_tool("v1.1")
        self.assertEqual(code, 0)
        self.assertIn("| CVE-2026-0001 | fs/resctrl/rdtgroup.c | fixed | a title |", report)
        code, report = self.run_tool(self.sha["intro"])
        self.assertEqual(code, 1)
        self.assertIn("| CVE-2026-0001 | fs/resctrl/rdtgroup.c | open | a title |", report)

    def test_bug_introduced_after_rev_does_not_affect_it(self):
        self.add_record(record("CVE-2026-0002", ["fs/resctrl/monitor.c"],
                               [{"version": self.sha["later"], "lessThan": UNKNOWN_SHA}]))
        code, report = self.run_tool("v1.1")
        self.assertEqual(code, 0)
        self.assertIn("| not affected |", report)

    def test_unknown_commits_fall_back_to_release_numbers_at_an_exact_tag(self):
        self.add_record(record("CVE-2026-0003", ["include/linux/intel_vsec.h"],
                               [{"version": UNKNOWN_SHA, "lessThan": "b" * 40}],
                               [{"version": "1.0", "status": "affected"},
                                {"version": "1.1", "status": "unaffected", "lessThanOrEqual": "*",
                                 "versionType": "original_commit_for_fix"}]))
        self.assertIn("| fixed (by version) |", self.run_tool("v1.1")[1])
        code, report = self.run_tool("v1.0")
        self.assertEqual(code, 1)
        self.assertIn("| open |", report)

    def test_undecidable_record_is_reported_and_fails(self):
        self.add_record(record("CVE-2026-0004", ["fs/resctrl/rdtgroup.c"], [{"version": UNKNOWN_SHA,
                                                                              "lessThan": "b" * 40}]))
        code, report = self.run_tool(self.sha["intro"])
        self.assertEqual(code, 1)
        self.assertIn("| unknown |", report)

    def test_other_files_and_kernfs_records_are_ignored(self):
        self.add_record(record("CVE-2026-0005", ["drivers/other.c"], [{"version": UNKNOWN_SHA}]))
        self.add_record(record("CVE-2026-0006", ["fs/kernfs/dir.c", "include/linux/kernfs.h"],
                               [{"version": UNKNOWN_SHA}]))
        code, report = self.run_tool("v1.0")
        self.assertEqual(code, 0)
        self.assertIn("0 records name", report)
        self.assertNotIn("CVE-2026-000", report.split("records name")[1])

    def test_lists_only_fix_commits_on_copied_paths_after_rev(self):
        self.add_record(record("CVE-2026-0001", ["fs/resctrl/rdtgroup.c"],
                               [{"version": self.sha["intro"], "lessThan": self.sha["fix"]}]))
        _, report = self.run_tool("v1.0")
        self.assertIn("2 commits in v1.0..HEAD", report)
        self.assertIn(self.sha["fix"][:12] + " fix bug", report)
        self.assertIn(self.sha["later"][:12] + " later fix", report)
        for absent in ("no trailer", "other path", "kernfs fix", "introduce bug"):
            self.assertNotIn(absent, report.split("carry")[1])
        _, report = self.run_tool("v1.1")
        self.assertIn("1 commits in v1.1..HEAD", report)

    def test_manifest_paths_leave_out_kernfs_and_comments(self):
        self.assertEqual(tool.manifest_paths(self.manifest),
                         ["fs/resctrl/rdtgroup.c", "fs/resctrl/monitor.c", "include/linux/intel_vsec.h"])

    def run_failing(self, rev="v1.0", message=""):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = tool.main(["--vulns", str(self.vulns), "--linux", str(self.linux), "--rev", rev,
                              "--manifest", str(self.manifest)])
        self.assertEqual(code, 2)
        self.assertIn(message, err.getvalue())

    def test_bad_input_exits_with_status_2_and_a_message(self):
        self.run_failing(message="no cve/published")  # the vulns directory doesn't exist
        self.add_record(record("CVE-2026-0001", ["fs/resctrl/rdtgroup.c"]))
        self.run_failing("no-such-ref", "not a commit")

    def test_a_manifest_without_copied_paths_is_rejected(self):
        self.add_record(record("CVE-2026-0001", ["fs/resctrl/rdtgroup.c"]))
        self.manifest.write_text("# nothing\nfs/kernfs/dir.c fs/kernfs/dir.c\n")
        self.run_failing(message="no resctrl or PMT paths")

    def test_a_shallow_clone_is_rejected(self):
        self.add_record(record("CVE-2026-0001", ["fs/resctrl/rdtgroup.c"]))
        shallow = self.tmp / "shallow"
        self.git("clone", "-q", "--depth", "1", "file://" + str(self.linux), str(shallow))
        self.linux = shallow
        self.run_failing("HEAD", "shallow clone")

    def test_a_failing_git_log_is_an_error_not_an_empty_list(self):
        self.add_record(record("CVE-2026-0001", ["fs/resctrl/rdtgroup.c"]))
        real = tool.git

        def fake(linux, *args):
            if args[0] == "log":
                return subprocess.CompletedProcess(args, 128, "", "fatal: bad object")
            return real(linux, *args)

        with mock.patch.object(tool, "git", fake):
            self.run_failing(message="git log")

    def test_a_failing_merge_base_is_an_error_not_unaffected(self):
        self.add_record(record("CVE-2026-0001", ["fs/resctrl/rdtgroup.c"],
                               [{"version": self.sha["intro"], "lessThan": self.sha["fix"]}]))
        real = tool.git

        def fake(linux, *args):
            if args[0] == "merge-base":
                return subprocess.CompletedProcess(args, 128, "", "fatal: bad parent")
            return real(linux, *args)

        with mock.patch.object(tool, "git", fake):
            self.run_failing("v1.1", "merge-base")

    def test_each_copied_file_entry_is_judged_on_its_own(self):
        def git_entry(intro, fix):
            return {"version": intro, "lessThan": fix, "status": "affected", "versionType": "git"}

        # Two files share an introduction; only the first file's fix is in rev.
        self.add_record(record("CVE-2026-0010", ["fs/resctrl/rdtgroup.c"],
                               [{"version": self.sha["intro"], "lessThan": self.sha["fix"]}],
                               other=[("fs/resctrl/monitor.c",
                                       [git_entry(self.sha["intro"], self.sha["later"])])]))
        code, report = self.run_tool("v1.1")
        self.assertEqual(code, 1)
        self.assertIn("| open |", report)

    def test_an_undecidable_entry_is_not_hidden_by_a_fixed_one(self):
        self.add_record(record("CVE-2026-0011", ["fs/resctrl/rdtgroup.c"],
                               [{"version": self.sha["intro"], "lessThan": self.sha["fix"]}],
                               other=[("fs/resctrl/monitor.c",
                                       [{"version": UNKNOWN_SHA, "lessThan": "b" * 40,
                                         "status": "affected", "versionType": "git"}])]))
        code, report = self.run_tool(self.sha["fix"])
        self.assertEqual(code, 1)
        self.assertIn("| unknown |", report)

    def test_file_and_json_errors_exit_with_status_2(self):
        self.add_record(record("CVE-2026-0001", ["fs/resctrl/rdtgroup.c"]))
        self.manifest = self.tmp / "missing-manifest.txt"
        self.run_failing(message="missing-manifest.txt")
        self.manifest.write_text(MANIFEST)
        (self.vulns / "cve/published/2026/CVE-2026-0002.json").write_text("{not json")
        self.run_failing(message="Expecting")

    def test_a_stable_introduction_without_a_fix_is_ignored(self):
        # Real records list backported introductions that have no fix yet; their commits aren't in mainline.
        self.add_record(record("CVE-2026-0012", ["fs/resctrl/rdtgroup.c"],
                               [{"version": self.sha["intro"], "lessThan": self.sha["fix"]},
                                {"version": UNKNOWN_SHA}]))
        code, report = self.run_tool(self.sha["fix"])
        self.assertEqual(code, 0)
        self.assertIn("| fixed |", report)

    def test_a_later_unfixed_range_keeps_the_record_open(self):
        # Two introductions: the first is fixed in rev, the second isn't fixed yet.
        self.add_record(record("CVE-2026-0007", ["fs/resctrl/rdtgroup.c"],
                               [{"version": self.sha["intro"], "lessThan": self.sha["fix"]},
                                {"version": self.sha["fix"], "lessThan": self.sha["later"]}]))
        code, report = self.run_tool("v1.1")
        self.assertEqual(code, 1)
        self.assertIn("| open |", report)

    def test_stable_backport_commits_unknown_to_the_clone_are_ignored(self):
        self.add_record(record("CVE-2026-0008", ["fs/resctrl/rdtgroup.c"],
                               [{"version": self.sha["intro"], "lessThan": UNKNOWN_SHA},
                                {"version": "c" * 40, "lessThan": "d" * 40}]))
        code, report = self.run_tool(self.sha["intro"])
        self.assertEqual(code, 1)
        self.assertIn("| open |", report)

    def test_a_fix_for_an_unrelated_entry_does_not_close_the_copied_one(self):
        self.add_record(record("CVE-2026-0009", ["fs/resctrl/rdtgroup.c"],
                               [{"version": self.sha["intro"], "lessThan": UNKNOWN_SHA}],
                               other=[("drivers/other.c", [
                                   {"version": self.sha["intro"], "lessThan": self.sha["fix"],
                                    "status": "affected", "versionType": "git"}])]))
        code, report = self.run_tool("v1.1")
        self.assertEqual(code, 1)
        self.assertIn("| open |", report)
        self.assertIn("| CVE-2026-0009 | fs/resctrl/rdtgroup.c |", report)

    def test_version_intervals_decide_stable_tags(self):
        entries = [{"versions": [
            {"version": "6.6.10", "lessThan": "6.6.16", "status": "affected", "versionType": "semver"},
            {"version": "6.6.16", "lessThanOrEqual": "6.6.*", "status": "unaffected", "versionType": "semver"},
            {"version": "6.8", "status": "affected"},
            {"version": "0", "lessThan": "6.6.10", "status": "unaffected", "versionType": "semver"},
            {"version": "6.9", "lessThanOrEqual": "*", "status": "unaffected",
             "versionType": "original_commit_for_fix"}]}]
        self.assertEqual(tool.status_by_version(entries, "v6.6.12"), "open")
        self.assertEqual(tool.status_by_version(entries, "v6.6.20"), "fixed (by version)")
        self.assertEqual(tool.status_by_version(entries, "v6.6.5"), "not affected (by version)")
        self.assertEqual(tool.status_by_version(entries, "v6.8"), "open")
        self.assertEqual(tool.status_by_version(entries, "v6.9"), "fixed (by version)")
        self.assertEqual(tool.status_by_version(entries, "next-20260101"), "unknown")
        odd = [{"versions": [{"version": "6.6.x", "lessThan": "7", "status": "affected"}]}]
        self.assertEqual(tool.status_by_version(odd, "v6.6.1"), "unknown")

    def test_default_rev_is_the_makefile_pin(self):
        self.assertRegex(tool.default_rev(), r"^v\d+\.\d+")


if __name__ == "__main__":
    unittest.main()
