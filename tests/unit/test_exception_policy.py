#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Unprivileged exception/release-gate regressions using reports and real file hashes.

No selftest binary, module, integration runner or live feature test is executed.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta

CHECKER = pathlib.Path(__file__).resolve().parents[1] / "pytests/check_results.py"
SPEC = importlib.util.spec_from_file_location("exception_policy_checker", CHECKER)
checker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(checker)

KNOWN_TAP = ("TAP version 13\n1..3\nnot ok 1 MBM: test\nnot ok 2 MBA: test\nok 3 CMT: test\n"
             "# Totals: pass:1 fail:2 xfail:0 xpass:0 skip:0 error:0\n")


def tap(*statuses: str) -> str:
    counts = dict.fromkeys(("pass", "fail", "xfail", "xpass", "skip", "error"), 0)
    lines = ["TAP version 13", f"1..{len(statuses)}"]
    for number, status in enumerate(statuses, 1):
        counts[status] += 1
        code = "not ok" if status in ("fail", "error") else "ok"
        directive = f"# {status.upper()} " if status not in ("pass", "fail") else ""
        lines.append(f"{code} {number} {directive}check {number}")
    lines.append("# Totals: " + " ".join(f"{key}:{value}" for key, value in counts.items()))
    return "\n".join(lines) + "\n"


def feature_report(*results: tuple[str, str]) -> str:
    return json.dumps({
        "schema_version": 1, "suite": "live-features",
        "started_at": "2026-10-09T00:00:00+00:00",
        "finished_at": "2026-10-09T00:00:01+00:00",
        "results": [{"name": name, "status": status, "detail": "fixture"}
                    for name, status in results],
        "summary": {status.lower(): sum(value == status for _, value in results)
                    for status in ("PASS", "FAIL", "SKIP")},
    })


class Fixtures(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name)
        self.report = self.root / "report"
        self.exceptions = self.root / "exceptions.json"
        self.binary = self.root / "selftests"
        self.module = self.root / "module.ko"
        self.binary.write_bytes(b"historical selftest fixture\x00\xff")
        self.module.write_bytes(b"historical module fixture\x00\xfe")
        self.policy = {
            "schema_version": 1, "kernel": os.uname().release,
            "selftests_sha256": hashlib.sha256(self.binary.read_bytes()).hexdigest(),
            "module_sha256": hashlib.sha256(self.module.read_bytes()).hexdigest(),
            "expires": (date.today() + timedelta(days=2)).isoformat(),
            "reason": "Historical upstream IMC discovery bug",
            "issue": "https://github.com/example/resctrl-build/issues/123",
            "tests": ["MBM: test", "MBA: test"],
        }
        self.save_policy()

    def save_policy(self):
        self.exceptions.write_text(json.dumps(self.policy))

    def scope_args(self) -> tuple[str, ...]:
        return ("--exceptions", str(self.exceptions), "--selftests-binary", str(self.binary),
                "--module", str(self.module))

    def load_policy(self, **kwargs):
        return checker.selftest_exceptions(self.exceptions, self.policy["kernel"],
                                           self.binary, self.module, **kwargs)

    def run_check(self, kind: str, text: str | None, rc: int = 0,
                  *args: str) -> subprocess.CompletedProcess:
        if text is None:
            if self.report.exists():
                self.report.unlink()
        else:
            self.report.write_text(text)
        return subprocess.run([sys.executable, str(CHECKER), kind, str(self.report),
                               "--exit-code", str(rc), *args],
                              env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
                              text=True, capture_output=True, timeout=15)

    def assert_verdict(self, result, expected):
        self.assertEqual(result.returncode, 1 if expected == "FAIL" else 0,
                         result.stdout + result.stderr)
        self.assertIn(": " + expected, result.stdout)
        if expected == "FAIL":
            self.assertNotIn("exception accepted", result.stdout)


class ExceptionPolicyTests(Fixtures):
    def test_scoped_exception_accepts_exact_failures_and_prints_audit_fields(self):
        result = self.run_check("selftests", KNOWN_TAP, 1, *self.scope_args(), "--require-pass")
        self.assert_verdict(result, "PASS")
        self.assertIn("known failures: MBM: test, MBA: test", result.stdout)
        self.assertIn("exception accepted: tests=MBM: test, MBA: test", result.stdout)
        for key in ("reason", "expires", "issue"):
            self.assertIn(f"{key}={self.policy[key]}", result.stdout)

    def test_old_failures_without_exception_are_failures(self):
        for rc in (0, 1):
            self.assert_verdict(self.run_check("selftests", KNOWN_TAP, rc), "FAIL")

    def test_one_exact_historical_name_can_be_scoped(self):
        self.policy["tests"] = ["MBM: test"]
        self.save_policy()
        text = KNOWN_TAP.replace("not ok 2", "ok 2").replace("pass:1 fail:2", "pass:2 fail:1")
        self.assert_verdict(self.run_check("selftests", text, 1, *self.scope_args()), "PASS")
        self.assert_verdict(self.run_check("selftests", KNOWN_TAP, 1, *self.scope_args()), "FAIL")

    def test_failure_matching_is_not_prefix_or_glob_matching(self):
        for name in ("MBM: test extra", "MBM: test?", "MBM: test # unexpected", "OTHER: test"):
            with self.subTest(name=name):
                text = KNOWN_TAP.replace("MBM: test", name)
                self.assert_verdict(self.run_check("selftests", text, 1, *self.scope_args()), "FAIL")

    def test_direct_known_function_api_is_preserved(self):
        self.report.write_text(KNOWN_TAP)
        self.assertTrue(checker.selftests(self.report, 1, frozenset(self.policy["tests"])).startswith("PASS"))
        with self.assertRaises(ValueError):
            checker.selftests(self.report, 1, frozenset({"MBM:*", "MBA:*"}))

    def test_kernel_default_and_explicit_exact_release(self):
        self.policy["kernel"] = "6.1.0-historical-fixture"
        self.save_policy()
        self.assert_verdict(self.run_check("selftests", KNOWN_TAP, 1, *self.scope_args()), "FAIL")
        self.assert_verdict(self.run_check("selftests", KNOWN_TAP, 1, *self.scope_args(),
                                           "--kernel", self.policy["kernel"]), "PASS")
        for kernel in ("6.1.0", "6.1.0-historical-fixture-extra", "6.1.*", ""):
            with self.subTest(kernel=kernel):
                result = self.run_check("selftests", KNOWN_TAP, 1, *self.scope_args(), "--kernel", kernel)
                self.assert_verdict(result, "FAIL")
                self.assertIn("kernel mismatch", result.stdout)

    def test_each_hash_must_match_actual_file_contents(self):
        for artifact, key in ((self.binary, "selftests_sha256"), (self.module, "module_sha256")):
            with self.subTest(key=key):
                original = artifact.read_bytes()
                artifact.write_bytes(original + b"changed")
                result = self.run_check("selftests", KNOWN_TAP, 1, *self.scope_args())
                self.assert_verdict(result, "FAIL")
                self.assertIn(f"{key} mismatch", result.stdout)
                artifact.write_bytes(original)

    def test_full_lowercase_hashes_only(self):
        for key in ("selftests_sha256", "module_sha256"):
            original = self.policy[key]
            for value in (original.upper(), original[:-1], original + "0", "g" * 64,
                          " " + original, original + "\n", "", "*", 1, True, None, [], {}):
                with self.subTest(key=key, value=value):
                    self.policy[key] = value
                    self.save_policy()
                    with self.assertRaises(ValueError):
                        self.load_policy()
            self.policy[key] = original

    def test_expiry_is_strict_iso_date_and_inclusive(self):
        today = date(2030, 2, 3)
        for delta, accepted in ((-1, False), (0, True), (1, True)):
            with self.subTest(delta=delta):
                self.policy["expires"] = (today + timedelta(days=delta)).isoformat()
                self.save_policy()
                if accepted:
                    self.assertEqual(self.load_policy(today=today)[0], frozenset(self.policy["tests"]))
                else:
                    with self.assertRaisesRegex(ValueError, "expired"):
                        self.load_policy(today=today)

    def test_expired_policy_fails_cli(self):
        self.policy["expires"] = (date.today() - timedelta(days=1)).isoformat()
        self.save_policy()
        result = self.run_check("selftests", KNOWN_TAP, 1, *self.scope_args())
        self.assert_verdict(result, "FAIL")
        self.assertIn("expired", result.stdout)

    def test_malformed_expiry(self):
        for value in ("20300203", "2030-2-03", "2030-02-3", "2030-02-30", "2030-13-01",
                      "2030-02-03T00:00:00Z", "2030-W05-7", " 2030-02-03", "2030-02-03\n"):
            with self.subTest(value=value):
                self.policy["expires"] = value
                self.save_policy()
                with self.assertRaises(ValueError):
                    self.load_policy(today=date(2020, 1, 1))

    def test_schema_version_requires_integer_one(self):
        for value in (True, False, 1.0, "1", 0, 2, None, [], {}):
            with self.subTest(value=value):
                self.policy["schema_version"] = value
                self.save_policy()
                with self.assertRaisesRegex(ValueError, "schema_version"):
                    self.load_policy()

    def test_all_fields_required_and_no_unknown_keys(self):
        original = dict(self.policy)
        for missing in original:
            with self.subTest(missing=missing):
                self.policy = {key: value for key, value in original.items() if key != missing}
                self.save_policy()
                with self.assertRaisesRegex(ValueError, "keys"):
                    self.load_policy() if missing != "kernel" else checker.selftest_exceptions(
                        self.exceptions, original["kernel"], self.binary, self.module)
        self.policy = dict(original, allow_all=True)
        self.save_policy()
        with self.assertRaisesRegex(ValueError, "keys"):
            self.load_policy()

    def test_text_fields_are_nonempty_strings(self):
        for key in ("kernel", "reason", "issue", "expires"):
            original = self.policy[key]
            for value in ("", " \t\n", None, True, 1, [], {}):
                with self.subTest(key=key, value=value):
                    self.policy[key] = value
                    self.save_policy()
                    with self.assertRaisesRegex(ValueError, f"invalid exception {key}"):
                        self.load_policy()
            self.policy[key] = original

    def test_issue_requires_https_github_issue_url(self):
        for url in ("upstream bug", "http://github.com/org/repo/issues/1",
                    "https://example.com/org/repo/issues/1", "https://github.com.evil/org/repo/issues/1",
                    "https://github.com@evil/org/repo/issues/1", "https://github.com/org/repo",
                    "https://github.com/org/repo/issues/0", "https://github.com/org/repo/issues/*",
                    "https://github.com/org/repo/pull/1", "https://github.com/org/repo/issues/1\n"):
            with self.subTest(url=url):
                self.policy["issue"] = url
                self.save_policy()
                with self.assertRaisesRegex(ValueError, "issue URL"):
                    self.load_policy()

    def test_names_are_unique_nonempty_exact_supported_list(self):
        for tests in ([], "MBM: test", {}, None, True, [None], [1], [{}], [[]],
                      [""], [" "], ["*"], ["MBM:*"], ["MBA: test?"], ["CMT: test"],
                      ["MBM: test "], ["MBM: test", "MBM: test"], ["MBM: test", "bad"]):
            with self.subTest(tests=tests):
                self.policy["tests"] = tests
                self.save_policy()
                with self.assertRaises(ValueError):
                    self.load_policy()

    def test_policy_must_be_single_json_object_without_duplicate_keys(self):
        valid = json.dumps(self.policy)
        for text in ("", "{", "null", "true", "1", '"string"', "[]", f"[{valid}]", valid + valid,
                     valid[:-1] + ', "schema_version": 1}',
                     valid[:-1] + ', "tests": ["MBM: test"]}'):
            with self.subTest(text=text):
                self.exceptions.write_text(text)
                self.assert_verdict(self.run_check("selftests", KNOWN_TAP, 1, *self.scope_args()), "FAIL")

    def test_missing_policy_and_artifacts_fail_closed(self):
        for path in (self.exceptions, self.binary, self.module):
            with self.subTest(path=path):
                original = path.read_bytes()
                path.unlink()
                self.assert_verdict(self.run_check("selftests", KNOWN_TAP, 1, *self.scope_args()), "FAIL")
                path.mkdir()
                self.assert_verdict(self.run_check("selftests", KNOWN_TAP, 1, *self.scope_args()), "FAIL")
                path.rmdir()
                path.write_bytes(original)

    def test_waiver_never_hides_missing_malformed_or_inconsistent_tap(self):
        for text in (None, "", KNOWN_TAP.split("# Totals:")[0],
                     KNOWN_TAP.replace("pass:1", "pass:2"), KNOWN_TAP.replace("fail:2", "fail:0"),
                     KNOWN_TAP.replace("1..3", "1..4"), KNOWN_TAP.replace("ok 3", "ok 2"),
                     KNOWN_TAP + "crashed\n", KNOWN_TAP.replace("ok 3", "Bail out!\nok 3"),
                     tap("pass", "error"), tap("pass", "xpass")):
            with self.subTest(text=text):
                self.assert_verdict(self.run_check("selftests", text, 1, *self.scope_args()), "FAIL")

    def test_waiver_cannot_hide_unexpected_nonzero_exit(self):
        for rc in (2, 3, 4, 137, -11):
            with self.subTest(rc=rc):
                self.assert_verdict(self.run_check("selftests", KNOWN_TAP, rc, *self.scope_args()), "FAIL")
        self.assert_verdict(self.run_check("selftests", tap("pass"), 1, *self.scope_args()), "FAIL")

    def test_unscoped_known_failure_is_not_a_cli_option(self):
        for option in ("--known-failure", "--known-failures", "--known"):
            with self.subTest(option=option):
                result = self.run_check("selftests", KNOWN_TAP, 1, option, "MBM: test")
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("unrecognized arguments", result.stderr)
        result = self.run_check("selftests", KNOWN_TAP, 1, "--help")
        self.assertNotIn("--known-failure", result.stdout)

    def test_partial_scope_options_are_usage_errors(self):
        args = self.scope_args()
        for partial in (args[:2], args[2:4], args[4:], args[:4], args[2:], args[:2] + args[4:]):
            with self.subTest(args=partial):
                result = self.run_check("selftests", KNOWN_TAP, 1, *partial)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("must be supplied together", result.stderr)

    def test_exception_scope_options_only_apply_to_selftests(self):
        for option in ("--exceptions", "--selftests-binary", "--module", "--kernel"):
            with self.subTest(option=option):
                result = self.run_check("features", "", 0, option, "fixture")
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("apply to selftests only", result.stderr)


class RequiredPassTests(Fixtures):
    def test_selftest_skip_defaults_unchanged_but_release_gate_fails(self):
        for text in ("TAP version 13\n1..0 # SKIP unavailable\n", tap("skip", "skip")):
            for rc in (0, 4):
                with self.subTest(text=text, rc=rc):
                    self.assert_verdict(self.run_check("selftests", text, rc), "SKIP")
                    self.assert_verdict(self.run_check("selftests", text, rc, "--require-pass"), "FAIL")
                    self.assert_verdict(self.run_check("selftests", text, rc, *self.scope_args(),
                                                       "--require-pass"), "FAIL")

    def test_xfail_or_waived_failure_alone_is_not_an_actual_pass(self):
        self.assert_verdict(self.run_check("selftests", tap("xfail"), 0, "--require-pass"), "FAIL")
        text = KNOWN_TAP.replace("1..3", "1..2").replace("ok 3 CMT: test\n", "").replace("pass:1", "pass:0")
        self.assert_verdict(self.run_check("selftests", text, 1, *self.scope_args(), "--require-pass"), "FAIL")

    def test_mixed_actual_pass_and_skip_or_xfail_is_accepted(self):
        self.assert_verdict(self.run_check("selftests", tap("pass", "skip", "xfail"), 0,
                                           "--require-pass"), "PASS")
        text = feature_report(("working", "PASS"), ("unavailable", "SKIP"))
        self.assert_verdict(self.run_check("features", text, 0, "--require-pass"), "PASS")

    def test_feature_skip_default_unchanged_but_release_gate_fails(self):
        text = feature_report(("unavailable", "SKIP"))
        self.assert_verdict(self.run_check("features", text), "SKIP")
        self.assert_verdict(self.run_check("features", text, 0, "--require-pass"), "FAIL")

    def test_require_pass_never_upgrades_nonzero_or_malformed_reports(self):
        for kind, valid in (("selftests", tap("pass")),
                            ("features", feature_report(("working", "PASS")))):
            for rc in (1, 4, 137):
                with self.subTest(kind=kind, rc=rc):
                    self.assert_verdict(self.run_check(kind, valid, rc, "--require-pass"), "FAIL")
            for text in (None, "", "{", "null"):
                with self.subTest(kind=kind, text=text):
                    self.assert_verdict(self.run_check(kind, text, 0, "--require-pass"), "FAIL")


class RequiredFeatureTests(Fixtures):
    def test_repeatable_requirements_each_need_a_unique_pass(self):
        text = feature_report(("required AET", "PASS"), ("second", "PASS"), ("optional", "SKIP"))
        self.assert_verdict(self.run_check("features", text, 0, "--require-pass", "--require-feature",
                                           "required AET", "--require-feature", "second"), "PASS")

    def test_required_feature_missing_skipped_failed_or_duplicated(self):
        for results in ((), (("required AET", "SKIP"),), (("required AET", "FAIL"),),
                        (("required AET", "PASS"), ("required AET", "PASS")),
                        (("required AET", "PASS"), ("required AET", "SKIP")),
                        (("required AET extra", "PASS"),)):
            with self.subTest(results=results):
                text = feature_report(("unrelated", "PASS"), *results)
                self.assert_verdict(self.run_check("features", text, 0,
                                                   "--require-feature", "required AET"), "FAIL")

    def test_each_required_feature_is_checked_and_names_are_exact(self):
        text = feature_report(("required AET", "PASS"))
        for missing in ("second", "required *", "required AET ", "", " "):
            with self.subTest(missing=missing):
                self.assert_verdict(self.run_check("features", text, 0, "--require-feature",
                                                   "required AET", "--require-feature", missing), "FAIL")

    def test_required_feature_options_only_apply_to_features(self):
        result = self.run_check("selftests", "", 0, "--require-feature", "required AET")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("applies to features only", result.stderr)

    def test_required_pass_feature_does_not_hide_malformed_summary_or_exit(self):
        valid = feature_report(("required AET", "PASS"))
        for key, value in (("pass", 0), ("pass", True), ("fail", 1), ("skip", -1)):
            with self.subTest(key=key, value=value):
                report = json.loads(valid)
                report["summary"][key] = value
                self.assert_verdict(self.run_check("features", json.dumps(report), 0,
                                                   "--require-feature", "required AET"), "FAIL")
        self.assert_verdict(self.run_check("features", valid, 1, "--require-feature", "required AET"), "FAIL")


if __name__ == "__main__":
    unittest.main()
