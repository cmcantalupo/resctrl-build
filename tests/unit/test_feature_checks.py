#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Unprivileged regressions for resctrl-build's Python verdicts, not upstream algorithms.

Load the production checker by path so unittest discovery needs no PYTHONPATH
and cannot accidentally import a sibling project's test_features or common.
All filesystem fixtures are temporary; task writes and processes are mocked.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock


def load_features():
    directory = pathlib.Path(__file__).resolve().parents[1] / "pytests"
    common_spec = importlib.util.spec_from_file_location(
        "_resctrl_compat_verdict_common", directory / "common.py")
    feature_spec = importlib.util.spec_from_file_location(
        "_resctrl_compat_verdict_features", directory / "test_features.py")
    assert common_spec is not None and common_spec.loader is not None
    assert feature_spec is not None and feature_spec.loader is not None
    common = importlib.util.module_from_spec(common_spec)
    features = importlib.util.module_from_spec(feature_spec)
    # dataclasses needs its defining module registered during execution. Keep
    # the production script's absolute common import local to this load.
    with mock.patch.dict(sys.modules, {
            common_spec.name: common, feature_spec.name: features, "common": common}):
        common_spec.loader.exec_module(common)
        feature_spec.loader.exec_module(features)
    return features


features = load_features()
CHECKS = (features.check_counter_monotonicity, features.check_counter_liveness)


class CounterVerdictTests(unittest.TestCase):
    def run_check(self, check, pairs, expected):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            domains = []
            readings = {}
            for index, pair in enumerate(pairs):
                domain = root / f"mon_PERF_PKG_{index:02x}"
                domain.mkdir()
                counter = domain / "core_energy"
                counter.touch()
                domains.append(domain)
                readings[counter] = iter(pair)

            def read(path):
                value = next(readings[path])
                if isinstance(value, Exception):
                    raise value
                return value

            reporter = features.Reporter()
            with mock.patch.object(features, "read_text", side_effect=read), \
                    mock.patch.object(features.time, "sleep"), \
                    contextlib.redirect_stdout(io.StringIO()):
                if check is features.check_counter_liveness:
                    check(reporter, domains, "core_energy", 0)
                else:
                    check(reporter, domains, 0)
            self.assertEqual([result.status for result in reporter.results], [expected])
            self.assertEqual(reporter.exit_code(), int(expected == "FAIL"))
            return reporter

    def test_exact_decreases_fail_both_checks(self):
        for check in CHECKS:
            for pair in (("9007199254740993", "9007199254740992"),
                         ("35184372088831.999996", "35184372088831.999992"),
                         ("1.00000000000000000000000000001", "1")):
                with self.subTest(check=check.__name__, pair=pair):
                    self.run_check(check, [pair], "FAIL")

    def test_exact_increases_pass_both_checks(self):
        for check in CHECKS:
            for pair in (("9007199254740992", "9007199254740993"),
                         ("35184372088831.999992", "35184372088831.999996"),
                         ("1", "1.00000000000000000000000000001"), ("0", "0.000001")):
                with self.subTest(check=check.__name__, pair=pair):
                    self.run_check(check, [pair], "PASS")

    def test_unavailable_pairs_skip_both_checks(self):
        for check in CHECKS:
            for pair in (("Unavailable", "Unavailable"), ("10", "Unavailable"),
                         ("Unavailable", "10")):
                with self.subTest(check=check.__name__, pair=pair):
                    self.run_check(check, [pair], "SKIP")

    def test_hardware_error_on_either_read_fails_both_checks(self):
        for check in CHECKS:
            for pair in (("Error", "Error"), ("10", "Error"), ("Error", "10"),
                         ("Unavailable", "Error"), ("Error", "Unavailable")):
                with self.subTest(check=check.__name__, pair=pair):
                    reporter = self.run_check(check, [pair], "FAIL")
                    self.assertIn("hardware counter reported Error", reporter.results[0].detail)

    def test_malformed_nonfinite_and_negative_readings_fail(self):
        invalid = ("", "garbage", "NaN", "sNaN", "Infinity", "-Infinity", "inf",
                   "-1", "-0", "+1", "1e3", "1.", ".1", "1_000", "1\n2", "Unassigned")
        for check in CHECKS:
            for value in invalid:
                for other in ("10", "Unavailable"):
                    for pair in ((value, other), (other, value)):
                        with self.subTest(check=check.__name__, pair=pair):
                            self.run_check(check, [pair], "FAIL")

    def test_read_failure_on_either_sample_is_a_verdict(self):
        error = features.TestFailure("injected read failure")
        for check in CHECKS:
            for pair in ((error, "10"), ("10", error), ("Unavailable", error)):
                with self.subTest(check=check.__name__, pair=pair):
                    self.run_check(check, [pair], "FAIL")

    def test_idle_packages_do_not_prevent_liveness(self):
        pairs = [("10", "10"), ("20", "21"), ("Unavailable", "Unavailable")]
        for ordered in (pairs, list(reversed(pairs))):
            reporter = self.run_check(features.check_counter_liveness, ordered, "PASS")
            idle = f"mon_PERF_PKG_{ordered.index(('10', '10')):02x}"
            self.assertTrue(reporter.results[0].detail.endswith(f"; unchanged: {idle}"))

    def test_advancing_package_never_hides_a_bad_package(self):
        for check in CHECKS:
            for bad in (("20", "19"), ("Error", "Unavailable"),
                        ("Unavailable", "Error"), ("10", "NaN")):
                for pairs in ([("1", "2"), bad], [bad, ("1", "2")]):
                    with self.subTest(check=check.__name__, pairs=pairs):
                        self.run_check(check, pairs, "FAIL")

    def test_all_frozen_numeric_counters_fail_liveness(self):
        for pairs in ([("20", "20"), ("30", "30")],
                      [("20", "20.0")], [("020.0", "20.00")],
                      [("20", "20"), ("Unavailable", "Unavailable")]):
            with self.subTest(pairs=pairs):
                self.run_check(features.check_counter_liveness, pairs, "FAIL")

    def test_monotonicity_accepts_unchanged_and_partially_available_counters(self):
        self.run_check(features.check_counter_monotonicity,
                       [("0", "0.0"), ("1", "2"), ("Unavailable", "1")], "PASS")

    def test_empty_domains_skip_both_checks(self):
        for check in CHECKS:
            self.run_check(check, [], "SKIP")

    def test_missing_liveness_event_skips_without_reads(self):
        with tempfile.TemporaryDirectory() as temporary:
            reporter = features.Reporter()
            with mock.patch.object(features, "read_text") as read, \
                    contextlib.redirect_stdout(io.StringIO()):
                features.check_counter_liveness(
                    reporter, [pathlib.Path(temporary)], "core_energy", 0)
            read.assert_not_called()
            self.assertEqual([result.status for result in reporter.results], ["SKIP"])


class MonitorDataVerdictTests(unittest.TestCase):
    def test_snapshot_uses_the_same_numeric_and_error_rules(self):
        for values, expected in ((["1.000001"], "PASS"), (["Unavailable"], "SKIP"),
                                 (["1", "Unavailable"], "PASS"),
                                 (["Error"], "FAIL"), (["1", "Error"], "FAIL"),
                                 (["Unavailable", "Error"], "FAIL"),
                                 (["garbage"], "FAIL"), (["NaN"], "FAIL"),
                                 (["Infinity"], "FAIL"), (["-1"], "FAIL"),
                                 (["Unassigned"], "FAIL")):
            with self.subTest(values=values), tempfile.TemporaryDirectory() as temporary:
                root = pathlib.Path(temporary)
                for index, value in enumerate(values):
                    domain = root / f"mon_PERF_PKG_{index:02x}"
                    domain.mkdir()
                    (domain / "core_energy").write_text(value, encoding="ascii")
                reporter = features.Reporter()
                with contextlib.redirect_stdout(io.StringIO()):
                    domains = features.check_mon_data(reporter, root, {"core_energy"}, "group")
                self.assertEqual(len(domains), len(values))
                verdicts = [result.status for result in reporter.results
                            if "counter" in result.name]
                self.assertEqual(verdicts, [expected])
                self.assertEqual(reporter.exit_code(), int(expected == "FAIL"))


class FeaturePreflightTests(unittest.TestCase):
    def test_invalid_rmid_capacity_fails_before_any_mutation(self):
        for allocation_enabled in (False, True):
            for value in ("not-an-integer", "", "1.5", "0", "1", "-1", None):
                with self.subTest(allocation=allocation_enabled, value=value), \
                        tempfile.TemporaryDirectory() as temporary:
                    root = pathlib.Path(temporary) / "root"
                    info = root / "info" / "PERF_PKG_MON"
                    info.mkdir(parents=True)
                    (info / "num_rmids").write_text(value or "", encoding="ascii")
                    (info / "mon_features").write_text("core_energy\n", encoding="ascii")
                    if allocation_enabled:
                        allocation = root / "info" / "L3"
                        allocation.mkdir()
                        (allocation / "num_closids").write_text("8\n", encoding="ascii")
                    # rdt_get_tree() exposes CTRL_BASE even on monitoring-only
                    # mounts. Empty schemata must not imply allocation support.
                    for entry in features.ROOT_FILES - {"info"}:
                        path = root / entry
                        if entry in {"mon_data", "mon_groups"}:
                            path.mkdir()
                        else:
                            path.touch()
                    domain = root / "mon_data" / "mon_PERF_PKG_00"
                    domain.mkdir()
                    (domain / "core_energy").write_text("Unavailable", encoding="ascii")
                    before = set(root.rglob("*"))
                    report = pathlib.Path(temporary) / "report.json"
                    real_read = features.read_text
                    real_mkdir = pathlib.Path.mkdir

                    def read(path):
                        if value is None and path == info / "num_rmids":
                            raise features.TestFailure("injected capacity read failure")
                        return real_read(path)

                    def mkdir(path, *args, **kwargs):
                        # Permit only the report writer's directory outside the fake mount.
                        self.assertNotEqual(path, root, "must not mutate mount")
                        self.assertNotIn(root, path.parents, "must not create groups")
                        return real_mkdir(path, *args, **kwargs)

                    with mock.patch.object(features, "require_root"), \
                            mock.patch.object(features.time, "sleep"), \
                            mock.patch.object(features, "read_text", side_effect=read), \
                            mock.patch.object(features, "write_text", side_effect=AssertionError("must not write tasks")), \
                            mock.patch.object(features.subprocess, "Popen", side_effect=AssertionError("must not spawn")), \
                            mock.patch.object(pathlib.Path, "mkdir", autospec=True, side_effect=mkdir), \
                            mock.patch.object(pathlib.Path, "rmdir", side_effect=AssertionError("must not remove groups")), \
                            mock.patch.object(sys, "argv", ["test_features.py", "--root", str(root),
                                                          "--json-output", str(report)]), \
                            contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(features.main(), 1)
                    result = json.loads(report.read_text(encoding="utf-8"))
                    self.assertEqual(result["summary"]["fail"], 1)
                    failures = [entry for entry in result["results"] if entry["status"] == "FAIL"]
                    self.assertEqual(failures[0]["name"], "discovered RMIDs")
                    # Read-only root checks still run before the capacity guard.
                    statuses = {entry["name"]: entry["status"] for entry in result["results"]}
                    self.assertEqual(statuses["counter monotonicity"], "SKIP")
                    self.assertEqual(statuses["counter liveness"], "SKIP")
                    self.assertEqual(result["metadata"]["allocation_enabled"], allocation_enabled)
                    self.assertEqual(result["metadata"]["events"], ["core_energy"])
                    self.assertEqual(result["metadata"]["domains"], ["mon_PERF_PKG_00"])
                    expected_capacity = int(value) if value in {"0", "1", "-1"} else None
                    self.assertEqual(result["metadata"]["num_rmids"], expected_capacity)
                    self.assertEqual(set(root.rglob("*")), before)


class GroupRemovalCleanupTests(unittest.TestCase):
    def test_failure_cleanup_uses_explicit_root_and_still_removes_group(self):
        for reset_fails in (False, True):
            with self.subTest(reset_fails=reset_fails), \
                    tempfile.TemporaryDirectory() as temporary:
                root = pathlib.Path(temporary)
                task_parent = root / "control"
                parent = task_parent / "mon_groups"
                parent.mkdir(parents=True)
                group = parent / "check-remove"
                sleeper = mock.Mock(pid=12345)
                reporter = features.Reporter()
                real_rmdir = pathlib.Path.rmdir
                removals = []

                def remove(path):
                    self.assertEqual(path, group)
                    removals.append(path)
                    if len(removals) == 1:
                        raise OSError("injected removal failure")
                    return real_rmdir(path)

                def write(path, value):
                    self.assertEqual(value, "12345\n")
                    if path == root / "tasks":
                        # A dead PID cannot be reset through the live tasks ABI.
                        sleeper.terminate.assert_not_called()
                        if reset_fails:
                            raise features.TestFailure("injected reset failure")

                with mock.patch.object(features.subprocess, "Popen", return_value=sleeper), \
                        mock.patch.object(features, "write_text", side_effect=write) as writes, \
                        mock.patch.object(pathlib.Path, "rmdir", autospec=True, side_effect=remove), \
                        contextlib.redirect_stdout(io.StringIO()):
                    features.check_group_removal_reset(reporter, parent, task_parent, root, "check")
                self.assertEqual([result.status for result in reporter.results],
                                 ["FAIL", "FAIL"] if reset_fails else ["FAIL"])
                if reset_fails:
                    self.assertEqual(reporter.results[-1].name, "task cleanup")
                writes.assert_any_call(root / "tasks", "12345\n")
                sleeper.terminate.assert_called_once_with()
                sleeper.wait.assert_called_once_with(timeout=2)
                self.assertEqual(len(removals), 2)
                self.assertFalse(group.exists())

    def test_successful_removal_preserves_existing_verdict(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            sleeper = mock.Mock(pid=12345)
            reporter = features.Reporter()
            with mock.patch.object(features.subprocess, "Popen", return_value=sleeper), \
                    mock.patch.object(features, "write_text"), \
                    mock.patch.object(features, "read_text", return_value="12345"), \
                    contextlib.redirect_stdout(io.StringIO()):
                features.check_group_removal_reset(reporter, root, root, root, "check")
            self.assertEqual([result.status for result in reporter.results], ["PASS"])
            self.assertFalse((root / "check-remove").exists())
            sleeper.terminate.assert_called_once_with()
            sleeper.wait.assert_called_once_with(timeout=2)

    def test_existing_group_is_never_removed_or_assigned(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            group = root / "check-remove"
            group.mkdir()
            reporter = features.Reporter()
            with mock.patch.object(features.subprocess, "Popen") as spawn, \
                    mock.patch.object(features, "write_text") as write, \
                    mock.patch.object(pathlib.Path, "rmdir") as remove, \
                    contextlib.redirect_stdout(io.StringIO()):
                features.check_group_removal_reset(reporter, root, root, root, "check")
            spawn.assert_not_called()
            write.assert_not_called()
            remove.assert_not_called()
            self.assertTrue(group.is_dir())
            self.assertEqual(reporter.exit_code(), 1)

    def test_spawn_failure_still_removes_owned_group(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            reporter = features.Reporter()
            with mock.patch.object(features.subprocess, "Popen", side_effect=OSError("spawn")), \
                    mock.patch.object(features, "write_text") as write, \
                    contextlib.redirect_stdout(io.StringIO()):
                features.check_group_removal_reset(reporter, root, root, root, "check")
            write.assert_not_called()
            self.assertFalse((root / "check-remove").exists())
            self.assertEqual(reporter.exit_code(), 1)


class FeatureFixtureCase(unittest.TestCase):
    """Every main invocation targets a temporary tree; live boundaries fail shut."""
    def setUp(self):
        self.contexts = contextlib.ExitStack()
        self.addCleanup(self.contexts.close)
        self.contexts.enter_context(mock.patch.object(features, "require_root"))
        self.contexts.enter_context(mock.patch.object(features.time, "sleep"))
        self.contexts.enter_context(mock.patch.object(features, "write_text",
                                                     side_effect=AssertionError("unmocked ABI write")))
        self.contexts.enter_context(mock.patch.object(features.subprocess, "Popen",
                                                     side_effect=AssertionError("must not spawn")))
        self.contexts.enter_context(mock.patch.object(features.os, "killpg",
                                                     side_effect=AssertionError("must not signal")))
        self.contexts.enter_context(mock.patch.object(features.os, "fork",
                                                     side_effect=AssertionError("must not fork")))

    def fixture(self, *, allocation=False, monitors=("L3_MON",), capacity=8,
                value="1", event=None):
        temporary = pathlib.Path(self.contexts.enter_context(tempfile.TemporaryDirectory()))
        self.root = temporary / "root"
        self.report = temporary / "report.json"
        (self.root / "info").mkdir(parents=True)
        entries = set(features.ALLOCATION_ROOT_FILES)
        if allocation:
            info = self.root / "info" / "L3"
            info.mkdir()
            (info / "num_closids").write_text(str(capacity), encoding="ascii")
        if monitors:
            entries |= features.MONITORING_ROOT_FILES
        for entry in entries - {"info"}:
            path = self.root / entry
            if entry in {"mon_data", "mon_groups"}:
                path.mkdir()
            else:
                path.write_text("L3:0=ff\n" if allocation and entry == "schemata" else "",
                                encoding="ascii")
        for resource in monitors:
            info = self.root / "info" / resource
            info.mkdir()
            (info / "num_rmids").write_text(str(capacity), encoding="ascii")
            counter = event or ("core_energy" if resource == "PERF_PKG_MON" else "llc_occupancy")
            (info / "mon_features").write_text(counter + "\n", encoding="ascii")
            domain = self.root / "mon_data" / f"mon_{resource[:-4]}_00"
            domain.mkdir()
            (domain / counter).write_text(value, encoding="ascii")
        return self.root

    def l3_metadata(self, *, events=("mbm_total_bytes", "mbm_local_bytes"),
                    configs=(), mode=None, values=None):
        info = self.root / "info" / "L3_MON"
        (info / "mon_features").write_text("\n".join((*events, *configs)) + "\n", encoding="ascii")
        for config in configs:
            (info / config).write_text("0=0x7f\n", encoding="ascii")
        if mode is not None:
            (info / "mbm_assign_mode").write_text(mode, encoding="ascii")
        domain = self.root / "mon_data" / "mon_L3_00"
        for counter in domain.iterdir():
            counter.unlink()
        for event in events:
            (domain / event).write_text((values or {}).get(event, "1"), encoding="ascii")
        return info, domain

    @contextlib.contextmanager
    def no_mutations(self):
        before = {path: path.read_bytes() if path.is_file() else None
                  for path in self.root.rglob("*")}
        real_mkdir = pathlib.Path.mkdir

        def mkdir(path, *args, **kwargs):
            # JSON output is outside the mount and still must complete.
            self.assertNotEqual(path, self.root, "must not mutate mount")
            self.assertNotIn(self.root, path.parents, "must not create groups")
            return real_mkdir(path, *args, **kwargs)

        with mock.patch.object(pathlib.Path, "mkdir", autospec=True, side_effect=mkdir), \
                mock.patch.object(pathlib.Path, "rmdir", side_effect=AssertionError("must not remove groups")):
            # setUp also forbids ABI writes, processes, fork and signals.
            yield
        self.assertEqual({path: path.read_bytes() if path.is_file() else None
                          for path in self.root.rglob("*")}, before)

    def invoke(self, *extra, mutation=None, real_mutations=False):
        def generic(reporter, root, args, caps):
            self.assertEqual(root, self.root)
            reporter.pass_("generic integration fixture")

        options = ({"wraps": features.run_integration_checks} if real_mutations else
                   {"side_effect": mutation or generic})
        argv = ["test_features.py", "--root", str(self.root),
                "--json-output", str(self.report), "--reuse-iterations", "1",
                "--lifecycle-workers", "1", "--lifecycle-cycles", "1", *extra]
        with mock.patch.object(features, "run_integration_checks", **options) as run, \
                mock.patch.object(sys, "argv", argv), \
                contextlib.redirect_stdout(io.StringIO()):
            code = features.main()
        data = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertEqual(code, int(data["summary"]["fail"] > 0))
        self.assertEqual(data["suite"], "live-features")
        self.assertIn("finished_at", data)
        self.assertEqual(sum(data["summary"].values()), len(data["results"]))
        return code, data, run

    @staticmethod
    def statuses(data):
        return {result["name"]: result["status"] for result in data["results"]}


class CapabilityDispatchTests(FeatureFixtureCase):
    def test_no_aet_l3_only_runs_generic_checks(self):
        self.fixture()
        code, data, run = self.invoke()
        self.assertEqual(code, 0)
        run.assert_called_once()
        caps = run.call_args.args[-1]
        self.assertTrue(caps.monitoring_enabled)
        self.assertFalse(caps.allocation_enabled)
        self.assertEqual(caps.num_rmids, 8)
        self.assertEqual(caps.events, {"L3_MON": {"llc_occupancy"}})
        statuses = self.statuses(data)
        self.assertEqual(statuses["AET monitoring"], "SKIP")
        self.assertEqual(statuses["root L3_MON counter syntax"], "PASS")
        self.assertEqual(statuses["generic integration fixture"], "PASS")
        self.assertNotIn("counter monotonicity", statuses)
        self.assertNotIn("counter liveness", statuses)
        self.assertEqual(data["metadata"]["monitor_resources"]["L3_MON"]["domains"], ["mon_L3_00"])

    def test_no_aet_allocation_only_and_mixed_roots_run_generic_checks(self):
        for monitors in ((), ("L3_MON",)):
            with self.subTest(monitors=monitors):
                self.fixture(allocation=True, monitors=monitors)
                code, data, run = self.invoke()
                self.assertEqual(code, 0)
                run.assert_called_once()
                caps = run.call_args.args[-1]
                self.assertTrue(caps.allocation_enabled)
                self.assertEqual(caps.monitoring_enabled, bool(monitors))
                self.assertEqual(caps.num_closids, 8)
                self.assertEqual(self.statuses(data)["discovered CLOSIDs"], "PASS")
                self.assertFalse(data["metadata"]["aet_present"])

    def test_required_absent_aet_gates_all_mutations_but_keeps_readonly_checks(self):
        for allocation, monitors in ((False, ("L3_MON",)), (True, ()), (True, ("L3_MON",))):
            with self.subTest(allocation=allocation, monitors=monitors):
                self.fixture(allocation=allocation, monitors=monitors)
                with self.no_mutations():
                    code, data, run = self.invoke("--require-aet", real_mutations=True)
                self.assertEqual(code, 1)
                run.assert_not_called()
                self.assertEqual(self.statuses(data)["required AET"], "FAIL")
                self.assertEqual(self.statuses(data)["root layout"], "PASS")
                if monitors:
                    self.assertEqual(self.statuses(data)["root L3_MON counter syntax"], "PASS")
                if allocation:
                    self.assertEqual(self.statuses(data)["discovered CLOSIDs"], "PASS")
                self.assertTrue(data["metadata"]["require_aet"])

    def test_present_malformed_aet_is_failure_not_optional_skip(self):
        cases = ("info-file", "missing-capacity", "missing-events", "empty-events",
                 "invalid-events", "duplicate-events", "encoding", "missing-domains", "wrong-events",
                 "bad-counter", "missing-mon-data", "orphan-domain")
        for case in cases:
            with self.subTest(case=case):
                root = self.fixture(monitors=("PERF_PKG_MON",))
                info = root / "info" / "PERF_PKG_MON"
                domain = root / "mon_data" / "mon_PERF_PKG_00"
                if case in {"info-file", "orphan-domain"}:
                    for path in info.iterdir():
                        path.unlink()
                    info.rmdir()
                    if case == "info-file":
                        info.touch()
                elif case == "missing-capacity":
                    (info / "num_rmids").unlink()
                elif case == "missing-events":
                    (info / "mon_features").unlink()
                elif case in {"empty-events", "invalid-events", "duplicate-events", "encoding"}:
                    (info / "mon_features").write_bytes(
                        {"empty-events": b"", "invalid-events": b"../core_energy",
                         "duplicate-events": b"core_energy\ncore_energy\n", "encoding": b"\xff"}[case])
                elif case in {"missing-domains", "missing-mon-data"}:
                    (domain / "core_energy").unlink()
                    domain.rmdir()
                    if case == "missing-mon-data":
                        (root / "mon_data").rmdir()
                elif case == "wrong-events":
                    (domain / "extra").write_text("1", encoding="ascii")
                else:
                    (domain / "core_energy").write_text("Error", encoding="ascii")
                # Do not let frozen counters mask a missed structural error.
                def advance(counters, interval):
                    return [(path, features.Decimal(1), features.Decimal(2)) for path in counters]

                for required in (False, True):
                    with mock.patch.object(features, "sample_counter_pairs", side_effect=advance):
                        code, data, run = self.invoke(*(["--require-aet"] if required else []))
                    self.assertEqual(code, 1)
                    self.assertTrue(data["metadata"]["aet_present"])
                    self.assertFalse(data["metadata"]["aet_usable"])
                    self.assertNotIn("AET monitoring", self.statuses(data))
                    if required:
                        self.assertEqual(self.statuses(data)["required AET"], "FAIL")
                    run.assert_not_called()

    def test_unavailable_aet_is_optional_but_not_required_success(self):
        for required in (False, True):
            with self.subTest(required=required):
                self.fixture(monitors=("PERF_PKG_MON",), value="Unavailable")
                with self.no_mutations():
                    code, data, run = self.invoke(*(["--require-aet"] if required else []),
                                                  real_mutations=required)
                self.assertEqual(code, int(required))
                if required:
                    run.assert_not_called()
                else:
                    run.assert_called_once()
                statuses = self.statuses(data)
                self.assertEqual(statuses["counter monotonicity"], "SKIP")
                self.assertEqual(statuses["counter liveness"], "SKIP")
                if required:
                    self.assertEqual(statuses["required AET"], "FAIL")

    def test_required_aet_missing_liveness_event_fails(self):
        self.fixture(monitors=("PERF_PKG_MON",), event="package_energy")
        with self.no_mutations():
            code, data, run = self.invoke("--require-aet", real_mutations=True)
        self.assertEqual(code, 1)
        run.assert_not_called()
        self.assertEqual(self.statuses(data)["counter liveness"], "SKIP")
        self.assertEqual(self.statuses(data)["required AET"], "FAIL")

    def test_required_aet_frozen_counter_fails(self):
        self.fixture(monitors=("PERF_PKG_MON",))
        code, data, run = self.invoke("--require-aet")
        self.assertEqual(code, 1)
        run.assert_not_called()
        self.assertEqual(self.statuses(data)["counter liveness"], "FAIL")
        self.assertEqual(self.statuses(data)["required AET"], "FAIL")

    def test_required_aet_advancing_counter_preserves_verdicts(self):
        root = self.fixture(monitors=("PERF_PKG_MON",))
        counter = root / "mon_data" / "mon_PERF_PKG_00" / "core_energy"
        real_read = features.read_text
        readings = iter(("1", "2", "3", "4", "5"))
        with mock.patch.object(features, "read_text", side_effect=lambda path:
                               next(readings) if path == counter else real_read(path)):
            code, data, run = self.invoke("--require-aet")
        self.assertEqual(code, 0)
        run.assert_called_once()
        for name in ("PERF_PKG_MON info", "discovered RMIDs", "discovered monitoring events",
                     "root counter syntax", "counter monotonicity", "counter liveness", "required AET"):
            self.assertEqual(self.statuses(data)[name], "PASS")
        self.assertTrue(data["metadata"]["aet_usable"])
        self.assertEqual(data["metadata"]["events"], ["core_energy"])

    def test_generic_capacities_use_smallest_advertised_limit(self):
        root = self.fixture(allocation=True, monitors=("L3_MON", "PERF_PKG_MON"),
                            value="Unavailable")
        (root / "info" / "L3_MON" / "num_rmids").write_text("3", encoding="ascii")
        (root / "info" / "MB").mkdir()
        (root / "info" / "MB" / "num_closids").write_text("2", encoding="ascii")
        code, data, run = self.invoke()
        self.assertEqual(code, 0)
        self.assertEqual(run.call_args.args[-1].num_rmids, 3)
        self.assertEqual(data["metadata"]["num_closids"], 2)

    def test_preflight_errors_still_complete_json_without_mutation(self):
        for case in ("missing-root", "permission", "not-root", "bad-closids", "invalid-prefix"):
            with self.subTest(case=case), contextlib.ExitStack() as stack:
                self.fixture(allocation=True, monitors=())
                extra = []
                if case == "missing-root":
                    self.root = self.root / "missing"
                elif case == "permission":
                    stack.enter_context(mock.patch.object(features, "names", side_effect=PermissionError("denied")))
                elif case == "not-root":
                    stack.enter_context(mock.patch.object(features, "require_root",
                                                          side_effect=features.TestFailure("not root")))
                elif case == "bad-closids":
                    (self.root / "info" / "L3" / "num_closids").write_text("bad", encoding="ascii")
                else:
                    extra = ["--prefix", "../escape"]
                code, data, run = self.invoke(*extra)
                self.assertEqual(code, 1)
                run.assert_not_called()
                expected = "discovered CLOSIDs" if case == "bad-closids" else "live feature checks"
                self.assertEqual(self.statuses(data)[expected], "FAIL")

    def test_mutation_errors_preserve_partial_results_and_complete_json(self):
        for error in (OSError("mutation"), features.TestFailure("assignment"),
                      UnicodeError("counter encoding")):
            with self.subTest(error=error):
                self.fixture()

                def fail(reporter, root, args, caps):
                    reporter.pass_("mutation began")
                    raise error

                code, data, run = self.invoke(mutation=fail)
                self.assertEqual(code, 1)
                run.assert_called_once()
                self.assertEqual(self.statuses(data)["mutation began"], "PASS")
                self.assertEqual(self.statuses(data)["live feature checks"], "FAIL")


class AllocationPreflightTests(FeatureFixtureCase):
    def test_monitoring_only_ctrl_base_files_do_not_advertise_allocation(self):
        root = self.fixture()
        self.assertEqual((root / "schemata").read_text(), "")
        self.assertTrue(features.ALLOCATION_ROOT_FILES <= features.names(root))
        code, data, run = self.invoke()
        self.assertEqual(code, 0)
        run.assert_called_once()
        self.assertFalse(data["metadata"]["allocation_enabled"])
        self.assertIsNone(data["metadata"]["num_closids"])
        self.assertNotIn("discovered CLOSIDs", self.statuses(data))

    def test_allocation_info_without_schemata_fails_instead_of_downgrading(self):
        root = self.fixture(allocation=True)
        (root / "schemata").unlink()
        with self.no_mutations():
            code, data, run = self.invoke(real_mutations=True)
        self.assertEqual(code, 1)
        self.assertTrue(data["metadata"]["allocation_enabled"])
        self.assertEqual(self.statuses(data)["root layout"], "FAIL")
        run.assert_not_called()

    def test_allocation_info_names_and_capacity_drive_dispatch(self):
        for resource in ("L2", "L3CODE", "L3DATA", "MB", "SMBA", "future_resource"):
            with self.subTest(resource=resource):
                root = self.fixture(allocation=True, monitors=())
                (root / "info" / "L3").rename(root / "info" / resource)
                code, data, run = self.invoke()
                self.assertEqual(code, 0)
                run.assert_called_once()
                self.assertTrue(data["metadata"]["allocation_enabled"])
                self.assertEqual(data["metadata"]["num_closids"], 8)

    def test_malformed_advertised_allocation_never_skips_or_mutates(self):
        cases = ("missing", "resource-file", "capacity-dir", "read-error", "encoding",
                 "", "bad", "1.5", "0", "1", "-1", "+8", "8_0")
        for monitors in ((), ("L3_MON",)):
            for case in cases:
                with self.subTest(monitors=monitors, case=case), contextlib.ExitStack() as stack:
                    root = self.fixture(allocation=True, monitors=monitors)
                    info = root / "info" / "L3"
                    capacity = info / "num_closids"
                    # A second valid resource must not hide a broken first one.
                    (root / "info" / "MB").mkdir()
                    (root / "info" / "MB" / "num_closids").write_text("8", encoding="ascii")
                    if case in {"missing", "resource-file", "capacity-dir"}:
                        capacity.unlink()
                        if case == "resource-file":
                            info.rmdir()
                            info.touch()
                        elif case == "capacity-dir":
                            capacity.mkdir()
                    elif case == "read-error":
                        real_read = features.read_text

                        def read(path):
                            if path == capacity:
                                raise features.TestFailure("injected num_closids read failure")
                            return real_read(path)

                        stack.enter_context(mock.patch.object(features, "read_text", side_effect=read))
                    elif case == "encoding":
                        capacity.write_bytes(b"\xff")
                    else:
                        capacity.write_text(case, encoding="ascii")
                    with self.no_mutations():
                        code, data, run = self.invoke(real_mutations=True)
                    self.assertEqual(code, 1)
                    run.assert_not_called()
                    self.assertTrue(data["metadata"]["allocation_enabled"])
                    self.assertIsNone(data["metadata"]["num_closids"])
                    self.assertEqual(self.statuses(data)["discovered CLOSIDs"], "FAIL")


class GenericMonitorMetadataTests(FeatureFixtureCase):
    def test_opaque_config_metadata_uses_readonly_routing_not_counter_parsing(self):
        configs = ("mbm_total_bytes_config", "mbm_local_bytes_config")
        for mode in (None, "[default]\n", "[default]\nmbm_event\n", "[mbm_event]\n"):
            for contents in ("opaque config metadata\nnot a counter\n", ""):
                with self.subTest(mode=mode, contents=contents):
                    self.fixture()
                    info, _ = self.l3_metadata(configs=configs, mode=mode)
                    for config in configs:
                        (info / config).write_text(contents, encoding="ascii")
                    with self.no_mutations(), \
                            mock.patch.object(features, "read_text", wraps=features.read_text) as read, \
                            mock.patch.object(features, "counter_number", wraps=features.counter_number) as number:
                        code, data, run = self.invoke()
                    self.assertEqual(code, 0, data["results"])
                    run.assert_called_once()
                    self.assertEqual(number.call_args_list, [mock.call("1"), mock.call("1")])
                    caps = run.call_args.args[-1]
                    self.assertEqual(caps.events["L3_MON"], features.MBM_EVENTS)
                    self.assertEqual(caps.config_features["L3_MON"], set(configs))
                    metadata = data["metadata"]["monitor_resources"]["L3_MON"]
                    self.assertEqual(metadata["events"], sorted(features.MBM_EVENTS))
                    self.assertEqual(metadata["config_features"], sorted(configs))
                    self.assertEqual(metadata["mbm_assign_mode"], mode.splitlines()[0].strip("[]") if mode else None)
                    for config in configs:
                        read.assert_any_call(info / config)
                        self.assertEqual(self.statuses(data)[f"L3_MON config {config}"], "PASS")
                    self.assertEqual(self.statuses(data)["root L3_MON counter syntax"], "PASS")

    def test_malformed_advertised_bmec_metadata_blocks_mutations(self):
        cases = ("missing", "directory", "encoding", "read-error", "orphan", "only-config")
        for case in cases:
            with self.subTest(case=case), contextlib.ExitStack() as stack:
                self.fixture()
                config = "mbm_total_bytes_config"
                info, _ = self.l3_metadata(configs=(config,))
                path = info / config
                if case in {"missing", "directory"}:
                    path.unlink()
                    if case == "directory":
                        path.mkdir()
                elif case == "encoding":
                    path.write_bytes(b"\xff")
                elif case == "read-error":
                    real_read = features.read_text

                    def read(candidate):
                        if candidate == path:
                            raise features.TestFailure("injected config read failure")
                        return real_read(candidate)

                    stack.enter_context(mock.patch.object(features, "read_text", side_effect=read))
                else:
                    events = ("mbm_local_bytes",) if case == "orphan" else ()
                    self.l3_metadata(events=events, configs=(config,))
                with self.no_mutations():
                    code, data, run = self.invoke(real_mutations=True)
                self.assertEqual(code, 1)
                run.assert_not_called()
                self.assertEqual(self.statuses(data)[f"L3_MON config {config}"], "FAIL")

    def test_config_suffix_does_not_make_aet_metadata_valid(self):
        root = self.fixture(monitors=("PERF_PKG_MON",), value="Unavailable")
        info = root / "info" / "PERF_PKG_MON"
        (info / "mon_features").write_text("core_energy\ncore_energy_config\n", encoding="ascii")
        (info / "core_energy_config").write_text("0=0x7f\n", encoding="ascii")
        with self.no_mutations():
            code, data, run = self.invoke(real_mutations=True)
        self.assertEqual(code, 1)
        run.assert_not_called()
        self.assertEqual(self.statuses(data)["PERF_PKG_MON config core_energy_config"], "FAIL")

    def test_unassigned_is_explicitly_unavailable_only_in_active_mbm_mode(self):
        for mode in (None, "[default]\n", "[default]\nmbm_event\n",
                     "[mbm_event]\n", "[mbm_event]\ndefault\n"):
            for mixed in (False, True):
                with self.subTest(mode=mode, mixed=mixed):
                    self.fixture()
                    events = ("mbm_total_bytes", "mbm_local_bytes") + (("llc_occupancy",) if mixed else ())
                    self.l3_metadata(events=events, mode=mode,
                                     values={event: "Unassigned" for event in features.MBM_EVENTS})
                    with self.no_mutations():
                        code, data, run = self.invoke()
                    enabled = mode is not None and mode.startswith("[mbm_event]")
                    self.assertEqual(code, int(not enabled))
                    if enabled:
                        run.assert_called_once()
                        expected = "PASS" if mixed else "SKIP"
                        self.assertEqual(self.statuses(data)["root L3_MON counter syntax"], expected)
                        evidence = [result for result in data["results"] if "counter availability" in result["name"]]
                        self.assertEqual(len(evidence), 2)
                        self.assertTrue(all(result["status"] == "SKIP" and "Unassigned" in result["detail"]
                                            for result in evidence))
                    else:
                        run.assert_not_called()

    def test_assignment_mode_never_excuses_other_bad_counters(self):
        for event, value in (("llc_occupancy", "Unassigned"), ("mbm_total_bytes", "Error"),
                             ("mbm_local_bytes", "garbage"), ("mbm_local_bytes", "NaN")):
            with self.subTest(event=event, value=value):
                self.fixture()
                self.l3_metadata(events=("llc_occupancy", "mbm_total_bytes", "mbm_local_bytes"),
                                 mode="[mbm_event]\n", values={event: value})
                with self.no_mutations():
                    code, data, run = self.invoke(real_mutations=True)
                self.assertEqual(code, 1)
                run.assert_not_called()
                self.assertEqual(self.statuses(data)[f"root L3_MON counter format mon_L3_00/{event}"], "FAIL")

    def test_l3_assignment_context_does_not_leak_into_aet(self):
        # Even an MBM-named file under AET must use the strict AET parser.
        for event in ("core_energy", "mbm_total_bytes"):
            with self.subTest(event=event):
                self.fixture(monitors=("L3_MON", "PERF_PKG_MON"), event=event, value="Unassigned")
                self.l3_metadata(mode="[mbm_event]\n",
                                 values={name: "Unassigned" for name in features.MBM_EVENTS})
                with self.no_mutations():
                    code, data, run = self.invoke(real_mutations=True)
                self.assertEqual(code, 1)
                run.assert_not_called()
                self.assertEqual(self.statuses(data)[f"root counter format mon_PERF_PKG_00/{event}"], "FAIL")

    def test_malformed_advertised_assignment_mode_fails_closed(self):
        for value in ("", "mbm_event", "[unknown]", "[default]\n[mbm_event]",
                      "[mbm_event]\nmbm_event", "directory", "encoding", "read-error"):
            with self.subTest(value=value), contextlib.ExitStack() as stack:
                self.fixture()
                info, _ = self.l3_metadata(mode=value)
                mode = info / "mbm_assign_mode"
                if value == "directory":
                    mode.unlink()
                    mode.mkdir()
                elif value == "encoding":
                    mode.write_bytes(b"\xff")
                elif value == "read-error":
                    real_read = features.read_text

                    def read(path):
                        if path == mode:
                            raise features.TestFailure("injected mode read failure")
                        return real_read(path)

                    stack.enter_context(mock.patch.object(features, "read_text", side_effect=read))
                with self.no_mutations():
                    code, data, run = self.invoke(real_mutations=True)
                self.assertEqual(code, 1)
                run.assert_not_called()
                self.assertEqual(self.statuses(data)["L3_MON preflight"], "FAIL")


class GenericMutationTests(FeatureFixtureCase):
    @contextlib.contextmanager
    def mutation_abi(self, *, cleanup_failure=False, assignment_failure=False,
                     collision=False, spawn_failure=False, group_data=None):
        """Mock only kernel mutation/process boundaries, not main's dispatch."""
        created = set()
        removed = []
        members = {}
        writes = []
        process = mock.Mock(pid=12345, stdin=None)
        real_mkdir, real_names, real_read = pathlib.Path.mkdir, features.names, features.read_text
        monitoring = (self.root / "mon_groups").exists()
        backing = pathlib.Path(self.contexts.enter_context(tempfile.TemporaryDirectory()))
        if group_data is None and monitoring:
            group_data = {domain.name: {counter.name: real_read(counter)
                                       for counter in domain.iterdir() if counter.is_file()}
                          for domain in (self.root / "mon_data").iterdir() if domain.is_dir()}

        def mkdir(path, *args, **kwargs):
            if self.root not in path.parents:
                return real_mkdir(path, *args, **kwargs)
            if collision:
                raise FileExistsError("not our group")
            self.assertNotIn(path, created)
            created.add(path)
            members[path] = set()
            # Independent backing files: group snapshots must never be
            # redirected to root counters, which hid dispatch regressions.
            data = backing / path.name / "mon_data"
            real_mkdir(data, parents=True)
            for domain_name, counters in (group_data or {}).items():
                domain = data / domain_name
                real_mkdir(domain)
                for event, value in counters.items():
                    (domain / event).write_text(value, encoding="ascii")

        def remove(path):
            self.assertIn(path, created, "only remove a successfully created group")
            if cleanup_failure:
                raise OSError("injected cleanup failure")
            removed.append(path)
            created.remove(path)

        def names(path):
            if path in created:
                return (features.MONITOR_FILES if path.parent.name == "mon_groups" else
                        features.CONTROL_FILES if monitoring else features.ALLOCATION_CONTROL_FILES)
            return real_names(path)

        def read(path):
            if path.parent in members:
                if path.name == "tasks":
                    return "\n".join(sorted(members[path.parent]))
                if path.name == "schemata":
                    return "L3:0=ff"
            return real_read(path)

        def write(path, value):
            writes.append((path, value))
            if path.name == "schemata":
                self.assertIn(path.parent, created)
                self.assertEqual(value, "L3:0=ff\n")
                return
            pid = value.strip()
            if pid == str(2 ** 31 - 1):
                raise features.TestFailure("No such process")
            self.assertEqual(pid, str(process.pid), "never assign the checker itself")
            if assignment_failure and path.parent in created:
                raise features.TestFailure("injected assignment failure")
            for tasks in members.values():
                tasks.discard(pid)
            if path.parent in created:
                members[path.parent].add(pid)

        real_snapshot = features.check_mon_data

        def snapshot(reporter, path, events, label, domain_prefix="mon_PERF_PKG_", **context):
            if path != self.root / "mon_data":
                self.assertIn(path.parent, created)
                self.assertEqual(path.name, "mon_data")
                path = backing / path.parent.name / "mon_data"
            return real_snapshot(reporter, path, events, label, domain_prefix, **context)

        with contextlib.ExitStack() as stack:
            for name in ("check_group_reuse", "check_parallel_groups", "check_lifecycle_stress",
                         "check_group_removal_reset", "check_fork_inheritance"):
                stack.enter_context(mock.patch.object(features, name))
            parallel = features.check_parallel_groups
            fork = features.check_fork_inheritance
            removal = features.check_group_removal_reset
            stack.enter_context(mock.patch.object(pathlib.Path, "mkdir", autospec=True, side_effect=mkdir))
            stack.enter_context(mock.patch.object(pathlib.Path, "rmdir", autospec=True, side_effect=remove))
            stack.enter_context(mock.patch.object(features, "names", side_effect=names))
            stack.enter_context(mock.patch.object(features, "read_text", side_effect=read))
            stack.enter_context(mock.patch.object(features, "write_text", side_effect=write))
            stack.enter_context(mock.patch.object(features, "check_mon_data", side_effect=snapshot))
            stack.enter_context(mock.patch.object(features, "wait_for", side_effect=lambda predicate: predicate()))
            spawn = stack.enter_context(mock.patch.object(features.subprocess, "Popen", return_value=process,
                                                          side_effect=OSError("spawn") if spawn_failure else None))
            yield created, removed, writes, process, parallel, fork, removal, spawn

    def test_generic_tasks_control_schemata_and_monitor_dispatch(self):
        for allocation, monitors in ((False, ("L3_MON",)), (True, ()), (True, ("L3_MON",))):
            with self.subTest(allocation=allocation, monitors=monitors):
                self.fixture(allocation=allocation, monitors=monitors)
                with self.mutation_abi() as (created, removed, writes, process, parallel, fork, removal, spawn):
                    code, data, run = self.invoke(real_mutations=True)
                self.assertEqual(code, 0, data["results"])
                run.assert_called_once()
                fork.assert_called_once()
                removal.assert_called_once()
                self.assertEqual(fork.call_args.args[1].parent,
                                 self.root / "mon_groups" if monitors else self.root)
                self.assertEqual(parallel.call_args.args[-2:], (7, "RMID" if monitors else "CLOSID"))
                statuses = self.statuses(data)
                for name in ("task assignment", "source membership removal", "root task reset", "invalid PID rejection"):
                    self.assertEqual(statuses[name], "PASS")
                if allocation:
                    self.assertEqual(statuses["control-group layout"], "PASS")
                    self.assertEqual(statuses["schemata round trip"], "PASS")
                else:
                    self.assertNotIn("schemata round trip", statuses)
                    self.assertTrue(all(path.name != "schemata" for path, _ in writes))
                    self.assertTrue(all(path.parent == self.root / "mon_groups" for path in removed))
                if monitors:
                    self.assertEqual(statuses["L3_MON group domain consistency"], "PASS")
                self.assertFalse(created)
                self.assertEqual(len(removed), 3 if allocation and monitors else 2)
                process.terminate.assert_called_once_with()
                process.wait.assert_called_once_with(timeout=2)

    def test_group_bmec_counter_set_excludes_config_metadata(self):
        self.fixture()
        self.l3_metadata(configs=("mbm_total_bytes_config",), mode="[default]\n")
        group_data = {"mon_L3_00": {"mbm_total_bytes": "20", "mbm_local_bytes": "10"}}
        with self.mutation_abi(group_data=group_data) as state:
            code, data, _ = self.invoke(real_mutations=True)
        self.assertEqual(code, 0, data["results"])
        self.assertEqual(self.statuses(data)["group L3_MON event set mon_L3_00"], "PASS")
        self.assertEqual(self.statuses(data)["L3_MON group domain consistency"], "PASS")
        self.assertFalse(state[0])

    def test_assignment_context_reaches_only_matching_group_resource(self):
        for aet_value in ("Unavailable", "Unassigned"):
            for occupancy in ("3", "Unassigned"):
                with self.subTest(aet_value=aet_value, occupancy=occupancy):
                    self.fixture(monitors=("L3_MON", "PERF_PKG_MON"), value="Unavailable")
                    # Numeric root MBM cannot exercise the group's Unassigned
                    # path. The same mode must reach the matching group resource.
                    self.l3_metadata(events=("llc_occupancy", "mbm_total_bytes", "mbm_local_bytes"),
                                     mode="[mbm_event]\ndefault\n")
                    group_data = {
                        "mon_L3_00": {"llc_occupancy": occupancy, "mbm_total_bytes": "Unassigned",
                                      "mbm_local_bytes": "Unassigned"},
                        "mon_PERF_PKG_00": {"core_energy": aet_value},
                    }
                    with self.mutation_abi(group_data=group_data) as state:
                        code, data, _ = self.invoke(real_mutations=True)
                    self.assertEqual(code, int("Unassigned" in {aet_value, occupancy}), data["results"])
                    statuses = self.statuses(data)
                    for event in features.MBM_EVENTS:
                        name = f"group L3_MON counter availability mon_L3_00/{event}"
                        self.assertEqual(statuses[name], "SKIP")
                    self.assertEqual(statuses["L3_MON group domain consistency"], "PASS")
                    self.assertEqual(statuses["group domain consistency"], "PASS")
                    if aet_value == "Unassigned":
                        self.assertEqual(statuses["group counter format mon_PERF_PKG_00/core_energy"], "FAIL")
                    if occupancy == "Unassigned":
                        self.assertEqual(statuses["group L3_MON counter format mon_L3_00/llc_occupancy"], "FAIL")
                    self.assertFalse(state[0])

    def test_group_unassigned_without_active_assignment_mode_fails(self):
        for mode in (None, "[default]\nmbm_event\n"):
            with self.subTest(mode=mode):
                self.fixture()
                self.l3_metadata(mode=mode)
                group_data = {"mon_L3_00": {event: "Unassigned" for event in features.MBM_EVENTS}}
                with self.mutation_abi(group_data=group_data) as state:
                    code, data, _ = self.invoke(real_mutations=True)
                self.assertEqual(code, 1)
                for event in features.MBM_EVENTS:
                    self.assertEqual(self.statuses(data)[f"group L3_MON counter format mon_L3_00/{event}"], "FAIL")
                self.assertFalse(state[0])

    def test_group_resource_domains_and_events_must_match_the_root(self):
        for mismatch in ("missing-resource", "wrong-domain", "wrong-event", "config-as-counter"):
            with self.subTest(mismatch=mismatch):
                self.fixture(monitors=("L3_MON", "PERF_PKG_MON"), value="Unavailable")
                group_data = {"mon_L3_00": {"llc_occupancy": "20"},
                              "mon_PERF_PKG_00": {"core_energy": "Unavailable"}}
                if mismatch == "missing-resource":
                    del group_data["mon_L3_00"]
                elif mismatch == "wrong-domain":
                    group_data["mon_L3_01"] = group_data.pop("mon_L3_00")
                elif mismatch == "wrong-event":
                    group_data["mon_L3_00"] = {"core_energy": "20"}
                else:
                    group_data["mon_L3_00"]["mbm_total_bytes_config"] = "0=0x7f"
                with self.mutation_abi(group_data=group_data) as state:
                    code, data, _ = self.invoke(real_mutations=True)
                self.assertEqual(code, 1)
                statuses = self.statuses(data)
                self.assertEqual(statuses["group domain consistency"], "PASS")
                expected = ("L3_MON group domain consistency" if mismatch in {"missing-resource", "wrong-domain"}
                            else "group L3_MON event set")
                self.assertEqual(statuses[expected], "FAIL")
                self.assertFalse(state[0])

    def test_one_nonroot_id_skips_only_two_group_move(self):
        for allocation, monitors in ((False, ("L3_MON",)), (True, ())):
            with self.subTest(allocation=allocation):
                self.fixture(allocation=allocation, monitors=monitors, capacity=2)
                with self.mutation_abi() as state:
                    code, data, _ = self.invoke(real_mutations=True)
                self.assertEqual(code, 0)
                self.assertEqual(state[4].call_args.args[-2], 1)
                statuses = self.statuses(data)
                self.assertEqual(statuses["task assignment"], "PASS")
                self.assertEqual(statuses["source membership removal"], "SKIP")
                self.assertFalse(state[0])

    def test_cleanup_failure_is_in_completed_report(self):
        self.fixture(allocation=True, monitors=())
        with self.mutation_abi(cleanup_failure=True) as state:
            code, data, _ = self.invoke(real_mutations=True)
        self.assertEqual(code, 1)
        self.assertEqual(self.statuses(data)["group cleanup"], "FAIL")
        self.assertEqual(len(state[0]), 2)
        state[3].wait.assert_called_once_with(timeout=2)

    def test_assignment_or_spawn_failure_cleans_only_owned_state(self):
        for failure in ("assignment_failure", "spawn_failure", "collision"):
            with self.subTest(failure=failure):
                self.fixture(allocation=True, monitors=())
                with self.mutation_abi(**{failure: True}) as state:
                    code, data, _ = self.invoke(real_mutations=True)
                self.assertEqual(code, 1)
                self.assertEqual(self.statuses(data)["live feature checks"], "FAIL")
                self.assertFalse(state[0])
                if failure == "assignment_failure":
                    state[3].wait.assert_called_once_with(timeout=2)
                    self.assertEqual(state[2][-1], (self.root / "tasks", "12345\n"))
                else:
                    self.assertFalse(state[2])
                    state[3].terminate.assert_not_called()
                if failure == "collision":
                    self.assertFalse(state[1])
                    state[7].assert_not_called()


class ProcessCleanupTests(unittest.TestCase):
    def test_fork_probe_owns_session_and_cleans_even_unobserved_children(self):
        for observed, assignment_error in ((True, False), (False, False), (False, True)):
            with self.subTest(observed=observed, assignment_error=assignment_error), \
                    tempfile.TemporaryDirectory() as temporary:
                root = pathlib.Path(temporary)
                parent = mock.Mock(pid=12345)
                reporter = features.Reporter()
                with mock.patch.object(features.subprocess, "Popen", return_value=parent) as spawn, \
                        mock.patch.object(features.os, "killpg") as killpg, \
                        mock.patch.object(features, "child_pids", return_value=[12346] if observed else []), \
                        mock.patch.object(features, "read_text", return_value="12345\n12346"), \
                        mock.patch.object(features, "write_text", side_effect=
                                          features.TestFailure("assignment") if assignment_error else None) as writes, \
                        mock.patch.object(features, "wait_for", side_effect=lambda predicate: predicate()), \
                        contextlib.redirect_stdout(io.StringIO()):
                    features.check_fork_inheritance(reporter, root / "group", root, root)
                self.assertTrue(spawn.call_args.kwargs["start_new_session"])
                compile(spawn.call_args.args[0][-1], "<fork fixture>", "exec")
                killpg.assert_called_once_with(parent.pid, features.signal.SIGTERM)
                parent.wait.assert_called_once_with(timeout=2)
                parent.stdin.close.assert_called_once_with()
                self.assertEqual(reporter.exit_code(), int(not observed or assignment_error))
                self.assertTrue(all(call.args[1] == "12345\n" for call in writes.call_args_list))
                self.assertEqual(writes.call_count, 1 if assignment_error else 3)

    def test_process_termination_and_kill_waits_are_bounded(self):
        for process_group in (False, True):
            for stuck in (False, True):
                with self.subTest(process_group=process_group, stuck=stuck):
                    process = mock.Mock(pid=12345, stdin=None)
                    timeout = features.subprocess.TimeoutExpired("fixture", 2)
                    process.wait.side_effect = [timeout, timeout if stuck else 0]
                    reporter = features.Reporter()
                    with mock.patch.object(features.os, "killpg") as killpg, \
                            contextlib.redirect_stdout(io.StringIO()):
                        features.stop_process(reporter, process, process_group=process_group)
                    self.assertEqual(process.wait.call_args_list, [mock.call(timeout=2), mock.call(timeout=2)])
                    if process_group:
                        self.assertEqual(killpg.call_args_list, [mock.call(12345, features.signal.SIGTERM),
                                                                mock.call(12345, features.signal.SIGKILL)])
                    else:
                        process.terminate.assert_called_once_with()
                        process.kill.assert_called_once_with()
                    self.assertEqual(reporter.exit_code(), int(stuck))

    def test_fork_observation_does_not_reread_a_disappearing_child(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            parent = mock.Mock(pid=12345)
            reporter = features.Reporter()
            with mock.patch.object(features.subprocess, "Popen", return_value=parent), \
                    mock.patch.object(features.os, "killpg"), \
                    mock.patch.object(features, "child_pids", side_effect=[[12346], []]) as children, \
                    mock.patch.object(features, "read_text", return_value=""), \
                    mock.patch.object(features, "write_text"), \
                    mock.patch.object(features, "wait_for", side_effect=lambda predicate: predicate()), \
                    contextlib.redirect_stdout(io.StringIO()):
                features.check_fork_inheritance(reporter, root / "group", root, root)
            children.assert_called_once_with(parent.pid)
            self.assertEqual(reporter.results[0].name, "fork inheritance")
            self.assertEqual(reporter.results[0].status, "FAIL")
            parent.wait.assert_called_once_with(timeout=2)


if __name__ == "__main__":
    unittest.main()
