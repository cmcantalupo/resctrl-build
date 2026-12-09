# SPDX-License-Identifier: GPL-2.0
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable


class TestFailure(RuntimeError):
    pass


def run(command: list[str], *, check: bool = True, capture: bool = True,
        env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        command,
        check=False,
        text=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
        env=env,
    )
    if check and result.returncode:
        raise TestFailure(
            f"command failed ({result.returncode}): {' '.join(command)}\n"
            f"stdout:\n{result.stdout or ''}\nstderr:\n{result.stderr or ''}"
        )
    return result


def require_root() -> None:
    if os.geteuid() != 0:
        raise TestFailure("this test requires root")


def require_dir(path: pathlib.Path, description: str) -> None:
    if not path.is_dir():
        raise TestFailure(f"{description} not found: {path}")


def read_text(path: pathlib.Path) -> str:
    try:
        return path.read_text(encoding="ascii").strip()
    except OSError as error:
        raise TestFailure(f"cannot read {path}: {error}") from error


def write_text(path: pathlib.Path, value: str) -> None:
    try:
        path.write_text(value, encoding="ascii")
    except OSError as error:
        raise TestFailure(f"cannot write {path}: {error}") from error


def wait_for(predicate, timeout: float = 2.0, interval: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def dump_json(path: pathlib.Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def load_json(path: pathlib.Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def parse_kernel_dirs(values: Iterable[str]) -> list[pathlib.Path]:
    paths = [pathlib.Path(value).resolve() for value in values]
    for path in paths:
        require_dir(path, "kernel build directory")
    return paths


@dataclass
class Result:
    name: str
    status: str
    detail: str = ""


class Reporter:
    def __init__(self, suite: str = "tests") -> None:
        self.suite = suite
        self.started_at = datetime.now(timezone.utc)
        self.results: list[Result] = []

    def pass_(self, name: str, detail: str = "") -> None:
        self.results.append(Result(name, "PASS", detail))
        print(f"PASS: {name}{': ' + detail if detail else ''}")

    def skip(self, name: str, detail: str) -> None:
        self.results.append(Result(name, "SKIP", detail))
        print(f"SKIP: {name}: {detail}")

    def fail(self, name: str, detail: str) -> None:
        self.results.append(Result(name, "FAIL", detail))
        print(f"FAIL: {name}: {detail}")

    def exit_code(self) -> int:
        return 1 if any(result.status == "FAIL" for result in self.results) else 0

    def summary(self) -> dict[str, int]:
        return {
            status.lower(): sum(result.status == status for result in self.results)
            for status in ("PASS", "FAIL", "SKIP")
        }

    def write_json(self, path: pathlib.Path, metadata: dict[str, object] | None = None) -> None:
        finished_at = datetime.now(timezone.utc)
        dump_json(path, {
            "schema_version": 1,
            "suite": self.suite,
            "started_at": self.started_at.isoformat(),
            "finished_at": finished_at.isoformat(),
            "duration_seconds": round((finished_at - self.started_at).total_seconds(), 6),
            "summary": self.summary(),
            "metadata": metadata or {},
            "results": [result.__dict__ for result in self.results],
        })

    def write_markdown(self, path: pathlib.Path,
                       metadata: dict[str, object] | None = None) -> None:
        summary = self.summary()
        lines = [
            f"# {self.suite} test report",
            "",
            f"- Passed: {summary['pass']}",
            f"- Failed: {summary['fail']}",
            f"- Skipped: {summary['skip']}",
        ]
        if metadata:
            lines.extend(["", "## Environment", ""])
            for key, value in sorted(metadata.items()):
                lines.append(f"- {key}: `{value}`")
        lines.extend(["", "## Results", "",
                      "| Status | Check | Detail |",
                      "| --- | --- | --- |"])
        for result in self.results:
            name = result.name.replace("|", "\\|").replace("\n", " ")
            detail = result.detail.replace("|", "\\|").replace("\n", "<br>")
            lines.append(f"| {result.status} | {name} | {detail} |")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
