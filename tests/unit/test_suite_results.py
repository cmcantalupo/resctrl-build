#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Unprivileged regressions for local integration verdicts and propagation.

Only report fixtures and extracted shell functions/control flow run here.
No integration entry point, privileged command, SSH or reboot is executed.
"""
from __future__ import annotations

import json
import hashlib
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta

TESTS = pathlib.Path(__file__).resolve().parents[1]
CONFORMANCE = TESTS / "conformance.sh"
TARGET = TESTS / "os-matrix/target.sh"
MATRIX = TESTS / "os-matrix/run-target.sh"
CHECKER = TESTS / "pytests/check_results.py"


def function(path: pathlib.Path, name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}", path.read_text(), re.M | re.S)
    if match is None:
        raise AssertionError(f"function {name} not found in {path}")
    return match[0] + "\n"


def array(path: pathlib.Path, name: str) -> str:
    match = re.search(rf"^{name}=\(.*?\)$", path.read_text(), re.M | re.S)
    if match is None:
        raise AssertionError(f"array {name} not found in {path}")
    return match[0] + "\n"


# resctrl_tests output when only the upstream num_of_imcs() bug fails.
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


def features(*statuses: str) -> dict:
    return {
        "schema_version": 1, "suite": "live-features",
        "started_at": "2026-10-08T00:00:00+00:00",
        "finished_at": "2026-10-08T00:00:01+00:00",
        "summary": {s.lower(): statuses.count(s) for s in ("PASS", "FAIL", "SKIP")},
        "results": [{"name": f"check {i}", "status": s, "detail": "fixture"}
                    for i, s in enumerate(statuses)],
    }


class Fixtures(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", LC_ALL="C",
                        fixture=str(self.root), py=str(CHECKER.parent),
                        out=str(self.root / "out"), trace=str(self.root / "trace"),
                        BASH_ENV="/dev/null")
        (self.root / "out").mkdir()

    def write(self, name: str, text: str) -> pathlib.Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def shell(self, code: str, **env) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", "--noprofile", "--norc", "-c", "set -euo pipefail\n" + code],
                              env=dict(self.env, **env), text=True, capture_output=True, timeout=15)

    def check(self, kind: str, text: str, rc: int = 0, *args: str) -> subprocess.CompletedProcess:
        report = self.write("report", text)
        return subprocess.run([sys.executable, str(CHECKER), kind, str(report),
                               "--exit-code", str(rc), *args], env=self.env,
                              text=True, capture_output=True, timeout=15)

    def assertVerdict(self, result, expected: str):
        self.assertEqual(result.returncode, 1 if expected == "FAIL" else 0,
                         result.stdout + result.stderr)
        self.assertIn(": " + expected, result.stdout)

    def exceptions(self, names=("MBM: test", "MBA: test")):
        binary = self.write("selftests", "historical binary")
        module = self.write("module.ko", "historical module")
        policy = self.write("exceptions.json", json.dumps({
            "schema_version": 1, "kernel": os.uname().release,
            "selftests_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
            "module_sha256": hashlib.sha256(module.read_bytes()).hexdigest(),
            "expires": (date.today() + timedelta(days=1)).isoformat(),
            "reason": "fixture of pre-iMC-fix historical evidence",
            "issue": "https://github.com/example/example/issues/1",
            "tests": list(names),
        }))
        return ("--exceptions", str(policy), "--selftests-binary", str(binary),
                "--module", str(module))


class ReportChecks(Fixtures):
    def test_complete_selftests_with_skips_and_xfail(self):
        self.assertVerdict(self.check("selftests", tap("pass", "skip", "xfail")), "PASS")

    def test_selftest_failures_with_totals_even_on_exit_zero(self):
        for status in ("fail", "error", "xpass"):
            for rc in (0, 1):
                with self.subTest(status=status, rc=rc):
                    self.assertVerdict(self.check("selftests", tap("pass", status), rc), "FAIL")

    def test_selftest_exit_status_is_not_overridden_by_passing_output(self):
        for rc in (1, 2, 3, 4, 137):
            with self.subTest(rc=rc):
                self.assertVerdict(self.check("selftests", tap("pass"), rc), "FAIL")

    def test_unavailable_and_all_skipped_are_explicit_skips(self):
        for text in ("TAP version 13\n1..0 # SKIP unavailable\n", tap("skip", "skip")):
            for rc in (0, 4):
                with self.subTest(text=text, rc=rc):
                    self.assertVerdict(self.check("selftests", text, rc), "SKIP")
            self.assertVerdict(self.check("selftests", text, 1), "FAIL")

    def test_skip_exit_does_not_hide_partial_or_failed_results(self):
        for text in (tap("pass", "skip"), tap("fail", "skip"),
                     "TAP version 13\n1..2\nok 1 # SKIP unavailable\n"):
            with self.subTest(text=text):
                self.assertVerdict(self.check("selftests", text, 4), "FAIL")

    def test_incomplete_and_malformed_tap(self):
        valid = tap("pass", "skip")
        invalid = ["", "# Totals: pass:1\n", valid.split("# Totals:")[0],
                   valid.replace("1..2\n", ""), valid.replace("1..2", "1..3"),
                   valid.replace("ok 2", "ok 1"), valid.replace("skip:1", "skip:0"),
                   valid.replace("ok 1", "ok x"), valid.replace("ok 2 # SKIP", "not ok 2 # SKIP"),
                   valid.replace("# Totals:", "# Totals malformed:"),
                   valid + "ok 3 extra\n", valid + "crashed after totals\n",
                   valid.replace("# Totals:", "not  ok 3 malformed\n# Totals:"),
                   valid.replace("1..2", "1..2\n1..2"),
                   valid.replace("ok 1", "Bail out! failed\nok 1"),
                   "TAP version 13\n1..0\n", "TAP version 13\n1..2 # SKIP unavailable\n"]
        for text in invalid:
            with self.subTest(text=text):
                self.assertVerdict(self.check("selftests", text), "FAIL")

    def test_skip_plan_must_be_complete_not_a_prefix_of_other_output(self):
        text = "TAP version 13\n1..0 # SKIP unavailable\ncrashed\n"
        self.assertVerdict(self.check("selftests", text, 4), "FAIL")

    def test_known_selftest_failures_are_named_not_hidden(self):
        known = self.exceptions()
        result = self.check("selftests", KNOWN_TAP, 1, *known)
        self.assertVerdict(result, "PASS")
        self.assertIn("known failures: MBM: test, MBA: test", result.stdout)
        self.assertVerdict(self.check("selftests", tap("pass"), 1, *known), "FAIL")
        self.assertVerdict(self.check("selftests", KNOWN_TAP, 137, *known), "FAIL")
        self.assertVerdict(self.check("selftests", KNOWN_TAP, 1,
                          *self.exceptions(("MBM: test",))), "FAIL")

    def test_complete_feature_reports_and_all_skipped(self):
        for statuses, verdict in ((["PASS", "SKIP"], "PASS"), (["SKIP"], "SKIP"),
                                  (["FAIL"], "FAIL")):
            with self.subTest(statuses=statuses):
                self.assertVerdict(self.check("features", json.dumps(features(*statuses))), verdict)

    def test_feature_exit_status_cannot_be_upgraded(self):
        for rc in (1, 4, 137):
            self.assertVerdict(self.check("features", json.dumps(features("PASS")), rc), "FAIL")

    def test_feature_completion_and_schema_required(self):
        invalid = ["", "{", "[]", "null", json.dumps(features())]
        changes = {"finished_at": None, "started_at": "bad", "schema_version": True,
                   "suite": "other", "results": [{"name": "partial", "status": "PASS"}],
                   "summary": {"pass": True, "fail": 0, "skip": 0}}
        for key, value in changes.items():
            report = features("PASS")
            report[key] = value
            invalid.append(json.dumps(report))
        report = features("FAIL")
        report["summary"] = {"pass": 1, "fail": 0, "skip": 0}
        invalid.append(json.dumps(report))
        for text in invalid:
            with self.subTest(text=text):
                self.assertVerdict(self.check("features", text), "FAIL")


class ConformanceFlow(Fixtures):
    def suite(self, label, *, statuses=("PASS",), tap_text=None, tap_rc=0, feature_rc=0,
              complete=True, tree=None):
        self.write(label + ".tap", tap_text if tap_text is not None else tap("pass"))
        self.write(label + ".tap-rc", str(tap_rc))
        self.write(label + ".feature-rc", str(feature_rc))
        self.write(label + ".txt", "".join(f"{s}: check {i}: fixture\n" for i, s in enumerate(statuses)))
        self.write(label + ".tree", json.dumps({"entries": {path: {"type": "file"}
                                                          for path in tree or ()}}))
        if complete:
            self.write(label + ".json", json.dumps(features(*statuses)))

    def run_flow(self, *, reference=True, legacy=False, require_aet=False, cleanup_rc=0):
        # Extract only suite functions and diagnostic/exit code, never the
        # module, mount safety checks or other live top-level commands.
        definitions = "".join(function(CONFORMANCE, name) for name in
                              ("fail", "gate", "check", "verdict", "run_suites",
                               "selftest_status", "feature_status"))
        definitions += array(CONFORMANCE, "known_selftest_failures")
        definitions += array(CONFORMANCE, "allowed_extra")
        if legacy:
            import shlex
            definitions += "known_selftest_failures=(" + shlex.join(self.exceptions()) + ")\n"
        tail = CONFORMANCE.read_text().split("\nunload_test_module || fail 'module unload failed'\n", 1)[1]
        code = definitions + r'''
mnt=/unused RESCTRL_MODNAME=fixture_module
selftests=/fixture-selftests
failures=()
mountpoint() { return 1; }
unmount_test() { echo "$label umount" >> "$trace"; mount_owned=0; }
cleanup_test_host() { echo cleanup >> "$trace"; return "$cleanup_rc"; }
sudo() {
    case $1 in
    env) cat "$fixture/$label.tap"; return "$(cat "$fixture/$label.tap-rc")" ;;
    python3)
        case $2 in
        */tree_snapshot.py) cp "$fixture/$label.tree" "${@: -1}" ;;
        */test_features.py)
            echo "$label features $*" >> "$trace"
            if [[ -f $fixture/$label.json ]]; then cp "$fixture/$label.json" "${@: -1}"; fi
            cat "$fixture/$label.txt"
            return "$(cat "$fixture/$label.feature-rc")" ;;
        *) echo 'unexpected Python runner' >&2; exit 99 ;;
        esac ;;
    mount|umount) echo "$label $1" >> "$trace" ;;
    *) echo "unexpected sudo: $*" >&2; exit 99 ;;
    esac
}
if (( ref )); then run_suites resctrl resctrl; fi
run_suites resctrl-build resctrl
''' + tail
        return self.shell(code, ref=str(int(reference)),
                          REQUIRE_AET=str(int(require_aet)), cleanup_rc=str(cleanup_rc))

    def test_equal_failures_are_parity_not_success(self):
        for label in ("resctrl", "resctrl-build"):
            self.suite(label, statuses=("FAIL",), tap_text=tap("fail"), tap_rc=1, feature_rc=1)
        result = self.run_flow()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("selftests: same result for every test", result.stdout)
        self.assertIn("== verdict: FAIL: resctrl-build selftests, resctrl-build features\n",
                      result.stdout)
        self.assertEqual((self.root / "trace").read_text().count("umount"), 2)

    def test_successful_parity(self):
        for label in ("resctrl", "resctrl-build"):
            self.suite(label)
        result = self.run_flow()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("== verdict: PASS", result.stdout)

    def test_kernel_failures_are_reported_but_do_not_gate(self):
        self.suite("resctrl", statuses=("FAIL",), feature_rc=1)
        self.suite("resctrl-build")
        result = self.run_flow()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("resctrl features: FAIL", result.stdout)
        self.assertIn("== verdict: PASS", result.stdout)

    def test_lost_kernel_pass_fails_parity(self):
        self.suite("resctrl", statuses=("PASS", "PASS"))
        self.suite("resctrl-build", statuses=("PASS", "SKIP"))
        result = self.run_flow()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("kernel PASSes lost:\nPASS: check 1\n", result.stdout)
        self.assertIn("== verdict: FAIL: behavioural parity\n", result.stdout)

    def test_known_selftest_failures_need_kernel_parity(self):
        kernel_pass = KNOWN_TAP.replace("not ok", "ok").replace("pass:1 fail:2", "pass:3 fail:0")
        for kernel_tap, kernel_rc, verdict in ((KNOWN_TAP, 1, "PASS"),
                                               (kernel_pass, 0, "FAIL: selftest parity")):
            with self.subTest(verdict=verdict):
                self.suite("resctrl", tap_text=kernel_tap, tap_rc=kernel_rc)
                self.suite("resctrl-build", tap_text=KNOWN_TAP, tap_rc=1)
                result = self.run_flow(legacy=True)
                self.assertEqual(result.returncode, int(verdict != "PASS"),
                                 result.stdout + result.stderr)
                self.assertIn("resctrl-build selftests: PASS", result.stdout)
                self.assertIn("known failures: MBM: test, MBA: test", result.stdout)
                self.assertIn("== verdict: " + verdict, result.stdout)

    def test_only_listed_extra_tree_entries_are_allowed(self):
        kernel = ["info", "info/L3_MON", "info/L3_MON/num_rmids", "mon_data"]
        aet = ["info/L3_MON/mbm_assign_mode", "info/PERF_PKG_MON",
               "info/PERF_PKG_MON/num_rmids", "mon_data/mon_PERF_PKG_00",
               "mon_data/mon_PERF_PKG_00/core_energy"]
        for extra, verdict in (([], "PASS"), (["info/L3_MON/unexpected"], "FAIL")):
            with self.subTest(extra=extra):
                self.suite("resctrl", tree=kernel)
                self.suite("resctrl-build", tree=kernel + aet + extra)
                result = self.run_flow()
                self.assertEqual(result.returncode, int(verdict == "FAIL"),
                                 result.stdout + result.stderr)
                self.assertIn("EXTRA: info/PERF_PKG_MON/num_rmids (allowed)", result.stdout)
                if extra:
                    self.assertIn("EXTRA: info/L3_MON/unexpected\n", result.stdout)
                    self.assertIn("== verdict: FAIL: tree parity", result.stdout)
                else:
                    self.assertIn("PASS: 4 entries match, 5 allowed extra", result.stdout)

    def test_no_reference_selftest_runner_failure_with_totals(self):
        self.suite("resctrl-build", tap_rc=1)
        result = self.run_flow(reference=False)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)

    def test_no_reference_complete_skip(self):
        self.suite("resctrl-build", statuses=("SKIP",), tap_rc=4,
                   tap_text="TAP version 13\n1..0 # SKIP unavailable\n")
        result = self.run_flow(reference=False)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("selftests: FAIL", result.stdout)
        self.assertIn("features: FAIL", result.stdout)

    def test_no_implicit_mbm_mba_waivers(self):
        for label in ("resctrl", "resctrl-build"):
            self.suite(label, tap_text=KNOWN_TAP, tap_rc=1)
        result = self.run_flow()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn("exception accepted", result.stdout)

    def test_improved_selftests_do_not_fail_parity(self):
        self.suite("resctrl", tap_text=KNOWN_TAP, tap_rc=1)
        self.suite("resctrl-build", tap_text=KNOWN_TAP.replace("not ok", "ok").replace(
            "pass:1 fail:2", "pass:3 fail:0"))
        result = self.run_flow()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_cleanup_failure_prevents_pass(self):
        self.suite("resctrl-build")
        result = self.run_flow(reference=False, cleanup_rc=1)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAIL: host cleanup", result.stdout)
        self.assertNotIn("== verdict: PASS", result.stdout)

    def test_required_aet_only_gates_module_phase(self):
        for label in ("resctrl", "resctrl-build"):
            self.suite(label)
        result = self.run_flow(require_aet=True)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("required AET", result.stdout)
        calls = (self.root / "trace").read_text().splitlines()
        self.assertNotIn("--require-aet", next(c for c in calls if c.startswith("resctrl features")))
        self.assertIn("--require-aet", next(c for c in calls if c.startswith("resctrl-build features")))
        report = features("PASS")
        report["results"][0]["name"] = "required AET"
        self.write("resctrl-build.json", json.dumps(report))
        result = self.run_flow(require_aet=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_stale_json_cannot_mask_incomplete_feature_output(self):
        self.suite("resctrl-build", complete=False)
        stale = self.write("out/resctrl-build-features.json", json.dumps(features("PASS")))
        result = self.run_flow(reference=False)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertFalse(stale.exists())
        self.assertIn("features: FAIL", result.stdout)

    def test_partial_selftests_do_not_abort_diagnostic_collection(self):
        self.suite("resctrl-build", tap_text="TAP version 13\n1..2\nok 1 partial\n")
        result = self.run_flow(reference=False)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("resctrl-build features: PASS", result.stdout)

    def test_status_normalization_preserves_names_and_skip_text(self):
        self.write("tap", tap("pass", "skip"))
        result = self.shell(function(CONFORMANCE, "selftest_status") + '\nselftest_status "$fixture/tap"')
        self.assertEqual(result.stdout, "ok check 1\nok # SKIP check 2\n")


class TargetFlow(Fixtures):
    def run_modes(self, failing=""):
        self.write("module.ko", "fixture")
        for script in ("smoke", "conformance"):
            stub = self.write(f"tests/{script}.sh", '''#!/bin/bash
set -eu
echo "${OUT##*/} $*" >> "$trace"
mkdir -p "$OUT"
echo 'PASS: check' > "$OUT/resctrl-features.txt"
echo 'PASS: check' > "$OUT/resctrl-build-features.txt"
echo 'selftests: same result for every test'
echo 'EXTRA: candidate-only-entry'
if [[ ${OUT##*/} == "$failing" ]]; then echo '== verdict: FAIL: resctrl-build selftests'; exit 1; fi
echo '== verdict: PASS'
''')
            stub.chmod(0o700)
        runner = function(TARGET, "run_tests")
        original = 'ko=/usr/lib/modules/$(uname -r)/extra/$(. "$d/buildinfo.env" && echo "$RESCTRL_MODNAME").ko'
        self.assertIn(original, runner)
        # Relocate only the module existence check to an unprivileged fixture.
        runner = runner.replace(original, 'ko=$fixture/module.ko')
        code = function(TARGET, "die") + function(TARGET, "conformance_verdict") + runner + r'''
sudo() { [[ $1 == dmesg ]] || exit 99; echo 'AET via fixture'; }
uname() { echo fixture; }
run_tests "$fixture"
'''
        return self.shell(code, failing=failing)

    def test_each_failed_mode_propagates_but_all_modes_run(self):
        for failing in ("smoke-default", "smoke-perf", "conformance-default", "conformance-perf"):
            with self.subTest(failing=failing):
                self.write("trace", "")
                result = self.run_modes(failing)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                calls = (self.root / "trace").read_text().splitlines()
                self.assertEqual([line.split()[0] for line in calls],
                                 ["smoke-default", "conformance-default", "smoke-perf", "conformance-perf"])
                self.assertTrue(all("rdt=perf" in line for line in calls[2:]))
                self.assertIn(failing.replace("-", " ") + ": FAIL", result.stdout)
                self.assertNotIn("PASS, resctrl-build adds", result.stdout)
                if failing.startswith("conformance"):
                    self.assertIn(failing.replace("-", " ")
                                  + ": FAIL (exit 1): resctrl-build selftests;", result.stdout)

    def test_all_modes_succeed(self):
        result = self.run_modes()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class MatrixFlow(Fixtures):
    def run_rows(self, stage="", labels=("bad", "good", "not-built")):
        for label in ("bad", "good"):
            self.write(f"out/{label}/.ok", "")
            self.write(f"out/{label}/buildinfo.env", f"KVER={label}-kernel\n")
        self.write("state", "home\n")
        self.write("next", "home\n")
        for marker in self.root.glob("*.tested"):
            marker.unlink()
        # Bootstrap and all remote helpers are excluded. Exercise the real row
        # loop/summary with allowlisted local mocks, including home-return order.
        loop = MATRIX.read_text().split("failed=0\n", 1)[1]
        code = function(MATRIX, "die") + function(MATRIX, "log") + r'''
home=home host=fixture rdir=/unused src=/unused here=/unused keep=0
on() {
    case "$*" in
    'uname -r') cat "$fixture/state" ;;
    'tar -C '*)
        # target.sh creates results only when the tests run.
        [[ -f $fixture/$label.tested ]] || return 2
        echo fixture; [[ $label != bad || $stage != collect ]] ;;
    *'tar -xf '*) cat >/dev/null ;;
    'sudo rm -rf '*) return 0 ;;
    *) echo "unexpected remote command: $*" >&2; exit 99 ;;
    esac
}
tar() { if [[ $1 == -xmf ]]; then cat >/dev/null; else echo fixture; fi; }
t() {
    echo "$label $*" >> "$trace"
    if [[ $1 == tests ]]; then : > "$fixture/$label.tested"; fi
    if [[ $1 == boot-once ]]; then echo "$2" > "$fixture/next"; fi
    if [[ $label == bad && $1 == tests && $stage == disconnect ]]; then
        echo home > "$fixture/state"
        return 255
    fi
    if [[ $label == bad && $1 == "$stage" && ${2:-} != home ]]; then return 1; fi
    return 0
}
boot_id() { echo fixture-boot; }
wait_new_boot() { echo "$label wait-new-boot" >> "$trace"; }
reboot_host() {
    if [[ $label == bad && $stage == boot ]]; then echo home > "$fixture/next"; fi
    cp "$fixture/next" "$fixture/state"
    echo "$label reboot $(cat "$fixture/state")" >> "$trace"
    echo home > "$fixture/next"
}
prev_boot_log() { echo "$label previous-boot" >> "$trace"; }
purge() {
    [[ $(cat "$fixture/state") == home ]] || exit 98
    echo "$label purge" >> "$trace"
}
set -- ''' + " ".join(labels) + r'''
failed=0
''' + loop
        return self.shell(code, stage=stage)

    def test_failed_rows_stay_failed_after_home_return_and_successful_row(self):
        for stage in ("install", "preflight", "boot", "after-boot", "tests", "disconnect", "collect"):
            with self.subTest(stage=stage):
                self.write("trace", "")
                result = self.run_rows(stage)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                trace = (self.root / "trace").read_text()
                self.assertLess(trace.index("bad purge"), trace.index("good install"))
                self.assertIn("good reboot home", trace)
                self.assertIn("good purge", trace)
                if stage in ("after-boot", "tests", "collect"):
                    self.assertLess(trace.index("bad reboot home"), trace.index("bad purge"))
                self.assertEqual("collecting artifacts" in result.stdout, stage == "collect")
                self.assertIn("== not-built: not built, FAIL", result.stdout)

    def test_successful_rows(self):
        result = self.run_rows(labels=("bad", "good"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_requested_row_that_was_not_built_fails(self):
        result = self.run_rows(labels=("good", "not-built"))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("== not-built: not built, FAIL", result.stdout)


if __name__ == "__main__":
    unittest.main()
