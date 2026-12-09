#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Validate completed reports from the existing integration runners, not parity."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
from collections import Counter
from datetime import date, datetime


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def unique_object(pairs: list[tuple[str, object]]) -> dict:
    """Do not let duplicate JSON keys silently overwrite exception scope."""
    result = {}
    for key, value in pairs:
        require(key not in result, f"duplicate exception key: {key}")
        result[key] = value
    return result


def sha256(path: pathlib.Path) -> str:
    require(path.is_file(), f"missing/non-file exception artifact: {path}")
    digest = hashlib.sha256()
    with path.open("rb") as artifact:
        for block in iter(lambda: artifact.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def selftest_exceptions(path: pathlib.Path, kernel: str,
                        selftests_binary: pathlib.Path, module: pathlib.Path,
                        *, today: date | None = None) -> tuple[frozenset[str], str]:
    """Validate one historical scope; expires is inclusive of that local date.

    Version 1 requires exactly the eight keys below. Only the two historical
    MBM/MBA result names are eligible, with no glob or prefix matching. The
    issue must be a canonical HTTPS github.com owner/repository/issues/number
    URL. Hashes describe the actual supplied files, not paths or build tags.
    """
    policy = json.loads(path.read_text(), object_pairs_hook=unique_object)
    require(isinstance(policy, dict), "exception policy is not an object")
    keys = {"schema_version", "kernel", "selftests_sha256", "module_sha256",
            "expires", "reason", "issue", "tests"}
    require(set(policy) == keys, "missing/unknown exception keys")
    require(type(policy["schema_version"]) is int and policy["schema_version"] == 1,
            "unknown exception schema_version")
    for key in keys - {"schema_version", "tests"}:
        require(isinstance(policy[key], str) and bool(policy[key].strip()),
                f"invalid exception {key}")
    require(policy["kernel"] == kernel, "exception kernel mismatch")
    require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", policy["expires"]) is not None,
            "exception expires must be YYYY-MM-DD")
    expires = date.fromisoformat(policy["expires"])
    require(expires >= (today if today is not None else date.today()),
            f"exception expired: {policy['expires']}")
    require(re.fullmatch(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/[1-9][0-9]*",
                         policy["issue"]) is not None, "invalid exception issue URL")
    tests = policy["tests"]
    require(isinstance(tests, list) and bool(tests), "empty/invalid exception tests")
    require(all(isinstance(name, str) and name in {"MBM: test", "MBA: test"}
                for name in tests), "unsupported exception test name (exact MBM/MBA names only)")
    require(len(set(tests)) == len(tests), "duplicate exception test names")
    for key, artifact in (("selftests_sha256", selftests_binary), ("module_sha256", module)):
        require(re.fullmatch(r"[0-9a-f]{64}", policy[key]) is not None,
                f"invalid exception {key}: expected full lowercase SHA-256")
        require(sha256(artifact) == policy[key], f"exception {key} mismatch")
    diagnostic = (f"exception accepted: tests={', '.join(tests)}; reason={policy['reason']}; "
                  f"expires={policy['expires']}; issue={policy['issue']}")
    return frozenset(tests), diagnostic


def selftests(path: pathlib.Path, exit_code: int, known: frozenset[str] = frozenset(),
              *, require_pass: bool = False) -> str:
    """Check the flat TAP emitted by kselftest.h (including its skip-only plan)."""
    lines = [line.strip() for line in path.read_text().splitlines() if line.strip()]
    require(bool(lines) and lines[0] == "TAP version 13", "missing TAP header")
    plan = None
    skip_plan = False
    skip_reason = ""
    totals = None
    counts: Counter[str] = Counter()
    known_failed: list[str] = []
    count = 0
    keys = ("pass", "fail", "xfail", "xpass", "skip", "error")
    for line in lines[1:]:
        require(totals is None, "output after TAP totals")
        require(not line.startswith("Bail out!"), "TAP bailout")
        match = re.fullmatch(r"1\.\.([0-9]+)(?:\s+#\s+SKIP(?:\s+(.*))?)?", line)
        if match:
            require(plan is None, "duplicate TAP plan")
            plan = int(match[1])
            skip_plan = "#" in line
            skip_reason = match[2] or "suite unavailable"
            require(not skip_plan or plan == 0, "SKIP plan must be 1..0")
            continue
        match = re.fullmatch(
            r"# Totals: pass:([0-9]+) fail:([0-9]+) xfail:([0-9]+) "
            r"xpass:([0-9]+) skip:([0-9]+) error:([0-9]+)", line)
        if match:
            totals = dict(zip(keys, map(int, match.groups())))
            continue
        require(not skip_plan, "output after skip-only plan")
        match = re.fullmatch(r"(ok|not ok) ([0-9]+)\s+(.+)", line)
        if match:
            require(int(match[2]) == count + 1, "missing/duplicate TAP result number")
            directive = re.search(r"#\s*(SKIP|XFAIL|XPASS|error)\b", match[3], re.I)
            kind = directive[1].lower() if directive else (
                "pass" if match[1] == "ok" else "fail")
            require((match[1] == "not ok") == (kind in ("fail", "error")),
                    "contradictory TAP status/directive")
            if kind == "fail" and match[3].strip() in known:
                known_failed.append(match[3].strip())
            counts[kind] += 1
            count += 1
            continue
        # Benchmark diagnostics need not have a '#' prefix. Never ignore a
        # malformed structural line just because other results look complete.
        require(not re.match(r"(?:ok\b|not\s+ok\b|1\.\.|#\s*Totals\b|TAP\s+version\b)", line),
                f"malformed TAP line: {line}")

    require(plan is not None and count == plan, "TAP plan/results incomplete")
    if skip_plan:
        # ksft_exit_skip() before any tests emits no Totals line.
        require(totals is None or not any(totals.values()), "nonempty skip-plan totals")
        require(exit_code in (0, 4), f"runner exit {exit_code}")
        require(not require_pass, "selftests require at least one PASS (skip-only plan)")
        return f"SKIP: {skip_reason} (exit {exit_code})"
    require(plan > 0 and totals is not None, "missing TAP results/totals")
    require(all(totals[key] == counts[key] for key in keys), "TAP totals/results mismatch")
    require(counts["fail"] == len(known_failed) and not counts["xpass"] and not counts["error"],
            f"selftest failures: {totals}")
    all_skipped = counts["skip"] == plan
    # kselftest exits KSFT_FAIL (1) for any failure, known or not.
    require(exit_code == 0 or (exit_code == 4 and all_skipped)
            or (exit_code == 1 and bool(known_failed)), f"runner exit {exit_code}")
    require(not require_pass or counts["pass"] > 0, "selftests require at least one PASS")
    known_text = f"; known failures: {', '.join(known_failed)}" if known_failed else ""
    return f"{'SKIP' if all_skipped else 'PASS'}: {totals} (exit {exit_code}){known_text}"


def features(path: pathlib.Path, exit_code: int, *, require_pass: bool = False,
             required_features: tuple[str, ...] = ()) -> str:
    """Reporter writes JSON only at completion; validate its schema and counts."""
    report = json.loads(path.read_text())
    require(isinstance(report, dict), "feature report is not an object")
    require(type(report.get("schema_version")) is int and report["schema_version"] == 1
            and report.get("suite") == "live-features", "unknown feature report schema/suite")
    for key in ("started_at", "finished_at"):
        require(isinstance(report.get(key), str) and bool(report[key]), f"missing {key}")
    started = datetime.fromisoformat(report["started_at"])
    finished = datetime.fromisoformat(report["finished_at"])
    require(started.tzinfo is not None and finished.tzinfo is not None and finished >= started,
            "invalid feature completion timestamps")
    results = report.get("results")
    require(isinstance(results, list) and bool(results), "empty/missing feature results")
    counts: Counter[str] = Counter()
    for result in results:
        require(isinstance(result, dict), "invalid feature result")
        require(isinstance(result.get("name"), str) and bool(result["name"].strip()),
                "missing feature name")
        require(result.get("status") in ("PASS", "FAIL", "SKIP"), "invalid feature status")
        require(isinstance(result.get("detail"), str), "invalid feature detail")
        counts[result["status"].lower()] += 1
    summary = report.get("summary")
    require(isinstance(summary, dict) and set(summary) == {"pass", "fail", "skip"},
            "missing/invalid feature summary")
    require(all(type(value) is int and value >= 0 and value == counts[key]
                for key, value in summary.items()), "feature summary/results mismatch")
    require(not counts["fail"], f"feature failures: {summary}")
    require(exit_code == 0, f"runner exit {exit_code}")
    require(not require_pass or counts["pass"] > 0, "features require at least one PASS")
    for name in required_features:
        require(isinstance(name, str) and bool(name.strip()), "empty/invalid required feature name")
        matches = [result for result in results if result["name"] == name]
        require(len(matches) == 1, f"required feature {name!r}: expected exactly one result")
        require(matches[0]["status"] == "PASS", f"required feature {name!r}: not PASS")
    return f"{'SKIP' if counts['skip'] == len(results) else 'PASS'}: {summary}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("kind", choices=("selftests", "features"))
    parser.add_argument("report", type=pathlib.Path)
    parser.add_argument("--exit-code", type=int, required=True)
    parser.add_argument("--require-pass", action="store_true",
                        help="require at least one actual PASS, not a skip-only report")
    parser.add_argument("--exceptions", type=pathlib.Path, metavar="PATH",
                        help="selftests only: scoped historical exception JSON (version 1)")
    parser.add_argument("--selftests-binary", type=pathlib.Path, metavar="PATH",
                        help="selftests only: actual binary, required with --exceptions")
    parser.add_argument("--module", type=pathlib.Path, metavar="PATH",
                        help="selftests only: actual module, required with --exceptions")
    parser.add_argument("--kernel", metavar="RELEASE",
                        help="selftests only: exact kernel release (default: os.uname().release)")
    parser.add_argument("--require-feature", action="append", default=[], metavar="NAME",
                        help="features only: require exactly one PASS result named NAME; repeatable")
    args = parser.parse_args()
    scope = (args.exceptions, args.selftests_binary, args.module)
    if args.kind != "selftests" and (any(value is not None for value in scope)
                                     or args.kernel is not None):
        parser.error("--exceptions, --selftests-binary, --module and --kernel apply to selftests only")
    if any(value is not None for value in scope) and not all(value is not None for value in scope):
        parser.error("--exceptions, --selftests-binary and --module must be supplied together")
    if args.require_feature and args.kind != "features":
        parser.error("--require-feature applies to features only")
    try:
        if args.kind == "selftests":
            known = frozenset()
            diagnostic = ""
            if args.exceptions is not None:
                known, diagnostic = selftest_exceptions(
                    args.exceptions, args.kernel if args.kernel is not None else os.uname().release,
                    args.selftests_binary, args.module)
            verdict = selftests(args.report, args.exit_code, known, require_pass=args.require_pass)
            if diagnostic:
                verdict += f"; {diagnostic}"
        else:
            verdict = features(args.report, args.exit_code, require_pass=args.require_pass,
                               required_features=tuple(args.require_feature))
    except (OSError, ValueError) as error:
        print(f"{args.kind}: FAIL: {error} (runner exit {args.exit_code}; {args.report})")
        return 1
    print(f"{args.kind}: {verdict}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
