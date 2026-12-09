#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
from __future__ import annotations

import argparse
import concurrent.futures
import errno
import math
import os
import pathlib
import re
import signal
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, field
from decimal import Decimal

from common import Reporter, TestFailure, read_text, require_dir, require_root, wait_for, write_text

ROOT_FILES = {"tasks", "cpus", "cpus_list", "schemata", "mode", "info", "mon_data", "mon_groups"}
MONITORING_ROOT_FILES = {"tasks", "info", "mon_data", "mon_groups"}
CONTROL_FILES = {"tasks", "cpus", "cpus_list", "schemata", "mode", "mon_data", "mon_groups"}
MONITOR_FILES = {"tasks", "mon_data"}
ALLOCATION_ROOT_FILES = ROOT_FILES - {"mon_data", "mon_groups"}
ALLOCATION_CONTROL_FILES = CONTROL_FILES - {"mon_data", "mon_groups"}
ALLOCATION_RESOURCES = {"L2", "L3", "L2CODE", "L2DATA", "L3CODE", "L3DATA", "MB", "SMBA"}
MBM_EVENTS = {"mbm_total_bytes", "mbm_local_bytes"}
COUNTER_VALUE = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")
CHECK_ERRORS = (OSError, TestFailure, ValueError, UnicodeError)


def names(path: pathlib.Path) -> set[str]:
    return {entry.name for entry in path.iterdir()}


def expect_entries(reporter: Reporter, name: str, path: pathlib.Path,
                   expected: set[str]) -> None:
    missing = expected - names(path)
    if missing:
        reporter.fail(name, "missing " + ", ".join(sorted(missing)))
    else:
        reporter.pass_(name)


def check_mon_data(reporter: Reporter, path: pathlib.Path,
                   expected_events: set[str], label: str,
                   domain_prefix: str = "mon_PERF_PKG_", *,
                   resource: str = "PERF_PKG_MON",
                   mbm_assign_mode: str | None = None) -> list[pathlib.Path]:
    domains = [entry for entry in path.iterdir()
               if entry.is_dir() and entry.name.startswith(domain_prefix)]
    if not domains:
        reporter.fail(f"{label} monitor domains", f"{path} has no {domain_prefix.rstrip('_')} domains")
        return []
    if len({domain.name for domain in domains}) != len(domains):
        reporter.fail(f"{label} domain uniqueness", "duplicate domain names")
    else:
        reporter.pass_(f"{label} domain uniqueness", f"{len(domains)} domain(s)")
    checked = 0
    unavailable = 0
    invalid = False
    for domain in domains:
        event_files = {entry.name for entry in domain.iterdir() if entry.is_file()}
        if event_files != expected_events:
            reporter.fail(f"{label} event set", f"{domain}: expected {sorted(expected_events)}, got {sorted(event_files)}")
        else:
            reporter.pass_(f"{label} event set {domain.name}", f"{len(event_files)} event(s)")
        for counter in domain.iterdir():
            if not counter.is_file():
                continue
            try:
                text = read_text(counter)
                # monitor.c only reports an unassigned counter for L3 MBM
                # events in mbm_event mode. Keep the AET parser strict.
                if (text == "Unassigned" and resource == "L3_MON"
                        and counter.name in MBM_EVENTS and mbm_assign_mode == "mbm_event"):
                    unavailable += 1
                    reporter.skip(f"{label} counter availability {domain.name}/{counter.name}",
                                  "Unassigned: MBM counter unavailable in mbm_event assignment mode")
                    continue
                value = counter_number(text)
            except TestFailure as error:
                reporter.fail(f"{label} counter format {domain.name}/{counter.name}", str(error))
                invalid = True
                continue
            if value is None:
                unavailable += 1
            else:
                checked += 1
    if invalid:
        return sorted(domains)
    if checked:
        reporter.pass_(f"{label} counter syntax", f"{checked} counter(s)")
    elif unavailable:
        reporter.skip(f"{label} counter syntax", f"all {unavailable} counter(s) unavailable")
    else:
        reporter.fail(f"{label} counter syntax", "no counter files")
    return sorted(domains)


def check_file_modes(reporter: Reporter, root: pathlib.Path,
                     monitors: list[str] | None = None) -> None:
    if monitors is None:
        monitors = ["PERF_PKG_MON"]
    paths = [root / "tasks"]
    paths.extend(root / "info" / resource / name for resource in monitors
                 for name in ("num_rmids", "mon_features"))
    invalid = [str(path) for path in paths if not stat.S_ISREG(path.stat().st_mode)]
    if invalid:
        reporter.fail("ABI file types", ", ".join(invalid))
    else:
        reporter.pass_("ABI file types", f"{len(paths)} regular files")


def counter_number(value: str) -> Decimal | None:
    if value == "Unavailable":
        return None
    if value == "Error":
        raise TestFailure("hardware counter reported Error")
    if not COUNTER_VALUE.fullmatch(value):
        raise TestFailure(f"invalid counter value: {value!r}")
    # Binary floats hide unit changes above 2**53 and small Q45.18 changes.
    return Decimal(value)


def sample_counter_pairs(counters: list[pathlib.Path], interval: float
                         ) -> list[tuple[pathlib.Path, Decimal | None, Decimal | None]]:
    initial = {counter: read_text(counter) for counter in counters}
    time.sleep(interval)
    pairs = []
    for counter in counters:
        current = read_text(counter)
        try:
            first = counter_number(initial[counter])
            # Validate both readings even when the first is unavailable.
            second = counter_number(current)
        except TestFailure as error:
            raise TestFailure(f"{counter}: {error}") from error
        pairs.append((counter, first, second))
    return pairs


def check_counter_monotonicity(reporter: Reporter, domains: list[pathlib.Path],
                               interval: float) -> None:
    counters = [counter for domain in domains for counter in sorted(domain.iterdir())
                if counter.is_file()]
    checked = 0
    try:
        for counter, first, second in sample_counter_pairs(counters, interval):
            if first is None or second is None:
                continue
            if second < first:
                raise TestFailure(f"{counter}: {first} -> {second}")
            checked += 1
    except TestFailure as error:
        reporter.fail("counter monotonicity", str(error))
        return
    if checked:
        reporter.pass_("counter monotonicity", f"{checked} counter(s)")
    else:
        reporter.skip("counter monotonicity", "no comparable numeric samples")


def cleanup_groups(reporter: Reporter, groups: list[pathlib.Path], label: str) -> None:
    """Only accept paths whose mkdir succeeded in this invocation."""
    for group in reversed(groups):
        try:
            group.rmdir()
        except OSError as error:
            reporter.fail(label, f"{group}: {error}")


def check_group_reuse(reporter: Reporter, parent: pathlib.Path, prefix: str,
                      iterations: int, resource: str = "RMID") -> None:
    try:
        for iteration in range(iterations):
            group = parent / f"{prefix}-reuse-{iteration}"
            group.mkdir()
            try:
                group.rmdir()
            except OSError:
                cleanup_groups(reporter, [group], f"{resource} lifecycle cleanup")
                raise
        reporter.pass_(f"{resource} lifecycle reuse", f"{iterations} create/remove cycles")
    except OSError as error:
        reporter.fail(f"{resource} lifecycle reuse", str(error))


def check_parallel_groups(reporter: Reporter, parent: pathlib.Path,
                          prefix: str, count: int, resource: str = "RMID") -> None:
    groups: list[pathlib.Path] = []
    try:
        for index in range(count):
            group = parent / f"{prefix}-parallel-{index}"
            group.mkdir()
            groups.append(group)
        reporter.pass_(f"parallel {resource} allocation", f"{len(groups)} simultaneous groups")
    except OSError as error:
        reporter.fail(f"parallel {resource} allocation", str(error))
    finally:
        cleanup_groups(reporter, groups, f"parallel {resource} cleanup")


def check_lifecycle_stress(reporter: Reporter, parent: pathlib.Path,
                           prefix: str, workers: int, cycles: int,
                           resource: str = "RMID") -> None:
    def churn(worker: int) -> None:
        for cycle in range(cycles):
            group = parent / f"{prefix}-churn-{worker}-{cycle}"
            group.mkdir()
            try:
                group.rmdir()
            except OSError:
                cleanup_groups(reporter, [group], f"{resource} lifecycle cleanup")
                raise

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
            futures = [executor.submit(churn, worker) for worker in range(workers)]
            for future in futures:
                future.result()
        reporter.pass_(f"concurrent {resource} lifecycle",
                       f"{workers} workers, {workers * cycles} cycles")
    except OSError as error:
        reporter.fail(f"concurrent {resource} lifecycle", str(error))


def check_counter_liveness(reporter: Reporter, domains: list[pathlib.Path],
                           event: str, interval: float) -> None:
    counters = [domain / event for domain in domains if (domain / event).is_file()]
    if not counters:
        reporter.skip("counter liveness", f"event {event} is unavailable")
        return
    checked = 0
    unchanged = []
    try:
        for counter, first, second in sample_counter_pairs(counters, interval):
            if first is None or second is None:
                continue
            if second < first:
                raise TestFailure(f"{counter}: decreased from {first} to {second}")
            checked += 1
            if second == first:
                unchanged.append(counter.parent.name)
    except TestFailure as error:
        reporter.fail("counter liveness", str(error))
        return
    if not checked:
        reporter.skip("counter liveness", "no comparable numeric samples")
    elif len(unchanged) == checked:
        reporter.fail("counter liveness", f"all {checked} comparable counter(s) unchanged")
    else:
        # Idle packages need not advance, but name them so a stuck one stays visible.
        detail = (f"{checked - len(unchanged)}/{checked} comparable counter(s) advanced, "
                  f"{interval}s")
        if unchanged:
            detail += "; unchanged: " + ", ".join(unchanged)
        reporter.pass_("counter liveness", detail)


def child_pids(pid: int) -> list[int]:
    children = pathlib.Path(f"/proc/{pid}/task/{pid}/children")
    try:
        return [int(value) for value in children.read_text(encoding="ascii").split()]
    except (FileNotFoundError, ProcessLookupError):
        return []


def stop_process(reporter: Reporter, process: subprocess.Popen[str],
                 *, process_group: bool = False) -> None:
    """Bound both waits; fork probes own a session so late children die too."""
    def send(sig: int) -> None:
        try:
            if process_group:
                os.killpg(process.pid, sig)
            elif sig == signal.SIGTERM:
                process.terminate()
            else:
                process.kill()
        except ProcessLookupError:
            pass
        except OSError as error:
            reporter.fail("process cleanup", f"PID {process.pid}: {error}")

    send(signal.SIGTERM)
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        send(signal.SIGKILL)
        try:
            process.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired) as error:
            reporter.fail("process cleanup", f"PID {process.pid}: {error}")
    except OSError as error:
        reporter.fail("process cleanup", f"PID {process.pid}: {error}")
    finally:
        if process.stdin is not None:
            try:
                process.stdin.close()
            except OSError as error:
                reporter.fail("process cleanup", str(error))


def reset_task(reporter: Reporter, root: pathlib.Path, pid: int) -> None:
    try:
        write_text(root / "tasks", f"{pid}\n")
    except CHECK_ERRORS as error:
        reporter.fail("task cleanup", f"PID {pid}: {error}")


def check_fork_inheritance(reporter: Reporter, group: pathlib.Path,
                           task_parent: pathlib.Path, root: pathlib.Path) -> None:
    # TERM stops both processes. The parent normally reaps its child before
    # exiting; session-wide KILL is the bounded fallback if either gets stuck.
    program = """
import os, signal, sys, time
child = None
def stop(signum, frame):
    raise SystemExit(0)
signal.signal(signal.SIGTERM, stop)
try:
    sys.stdin.readline()
    # Do not let TERM interrupt the parent's fork-result assignment: it must
    # know which child to reap, including one born during session shutdown.
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    try:
        child = os.fork()
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)
    time.sleep(30)
finally:
    if child:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        try:
            os.kill(child, signal.SIGTERM)
        except ProcessLookupError:
            pass
        os.waitpid(child, 0)
"""
    parent = None
    assigned = False
    try:
        parent = subprocess.Popen([sys.executable, "-c", program],
                                  stdin=subprocess.PIPE, text=True,
                                  start_new_session=True)
        write_text(task_parent / "tasks", f"{parent.pid}\n")
        assigned = True
        write_text(group / "tasks", f"{parent.pid}\n")
        assert parent.stdin is not None
        parent.stdin.write("fork\n")
        parent.stdin.flush()
        children: list[int] = []

        def observe_child() -> bool:
            children[:] = child_pids(parent.pid)
            return bool(children)

        if not wait_for(observe_child):
            reporter.fail("fork inheritance", "child process was not observed")
            return
        child = children[0]
        if wait_for(lambda: str(child) in read_text(group / "tasks").splitlines()):
            reporter.pass_("fork inheritance", f"child TID {child}")
        else:
            reporter.fail("fork inheritance", f"child TID {child} not in group")
    except CHECK_ERRORS as error:
        reporter.fail("fork inheritance", str(error))
    finally:
        if parent is not None:
            if assigned:
                reset_task(reporter, root, parent.pid)
            stop_process(reporter, parent, process_group=True)


def check_group_removal_reset(reporter: Reporter, parent: pathlib.Path,
                              task_parent: pathlib.Path, root: pathlib.Path,
                              prefix: str) -> None:
    group = parent / f"{prefix}-remove"
    sleeper = None
    created = assigned = False
    try:
        group.mkdir()
        created = True
        sleeper = subprocess.Popen(["sleep", "30"], text=True)
        write_text(task_parent / "tasks", f"{sleeper.pid}\n")
        assigned = True
        write_text(group / "tasks", f"{sleeper.pid}\n")
        group.rmdir()
        created = False
        if wait_for(lambda: str(sleeper.pid) in
                    read_text(task_parent / "tasks").splitlines()):
            reporter.pass_("group removal task reset")
        else:
            reporter.fail("group removal task reset", "task was not returned to its parent")
    except CHECK_ERRORS as error:
        reporter.fail("group removal task reset", str(error))
    finally:
        if sleeper is not None:
            if created and assigned:
                reset_task(reporter, root, sleeper.pid)
            stop_process(reporter, sleeper)
        if created:
            cleanup_groups(reporter, [group], "group removal cleanup")


@dataclass
class Capabilities:
    allocation_enabled: bool = False
    monitoring_enabled: bool = False
    aet_present: bool = False
    aet_usable: bool = False
    num_rmids: int | None = None
    num_closids: int | None = None
    events: dict[str, set[str]] = field(default_factory=dict)
    config_features: dict[str, set[str]] = field(default_factory=dict)
    mbm_assign_modes: dict[str, str] = field(default_factory=dict)
    domains: dict[str, list[pathlib.Path]] = field(default_factory=dict)


def read_mbm_assign_mode(info: pathlib.Path) -> str:
    path = info / "mbm_assign_mode"
    if not stat.S_ISREG(path.stat().st_mode):
        raise TestFailure(f"{path}: expected a regular file")
    # resctrl_mbm_assign_mode_show() brackets the active mode, then lists
    # the alternative only on hardware that supports switching modes.
    modes = read_text(path).splitlines()
    if modes in (["[default]"], ["[default]", "mbm_event"]):
        return "default"
    if modes in (["[mbm_event]"], ["[mbm_event]", "default"]):
        return "mbm_event"
    raise TestFailure(f"{path}: malformed assignment mode: {modes!r}")


def check_mon_configs(reporter: Reporter, info: pathlib.Path, resource: str,
                      events: set[str], configs: set[str]) -> None:
    """Check advertised config files are readable metadata, not counter data."""
    for config in sorted(configs):
        name = f"{resource} config {config}"
        path = info / config
        try:
            event = config.removesuffix("_config")
            if resource != "L3_MON" or event not in MBM_EVENTS & events:
                raise TestFailure(f"{path}: no matching configurable L3 MBM event")
            if not stat.S_ISREG(path.stat().st_mode):
                raise TestFailure(f"{path}: expected a regular file")
            read_text(path)
            reporter.pass_(name)
        except CHECK_ERRORS as error:
            reporter.fail(name, str(error))


def discover_capabilities(reporter: Reporter, root: pathlib.Path,
                          args: argparse.Namespace, caps: Capabilities) -> None:
    """Read-only preflight. Any failure prevents the mutation phase."""
    entries = names(root)
    info = root / "info"
    resources = names(info)
    monitors = sorted(name for name in resources if name.endswith("_MON"))
    # rdt_get_tree() adds CTRL_BASE files even without allocation; schemata
    # can legitimately be empty. Allocation info dirs advertise num_closids.
    # Keep malformed dirs (and known resource names with the wrong type) as
    # evidence to validate, rather than silently downgrading to monitoring.
    allocations = sorted(name for name in resources if not name.endswith("_MON")
                         and (name in ALLOCATION_RESOURCES or (info / name).is_dir()))
    caps.allocation_enabled = bool(allocations)
    caps.monitoring_enabled = bool(monitors or entries & {"mon_data", "mon_groups"})
    caps.aet_present = "PERF_PKG_MON" in resources
    # Orphaned AET domains are malformed evidence, not absent capability.
    if "mon_data" in entries and any(
            name.startswith("mon_PERF_PKG_") for name in names(root / "mon_data")):
        caps.aet_present = True
        if "PERF_PKG_MON" not in monitors:
            monitors.append("PERF_PKG_MON")
    expected = {"tasks", "info"}
    if caps.allocation_enabled:
        expected |= ALLOCATION_ROOT_FILES
    if caps.monitoring_enabled:
        expected |= MONITORING_ROOT_FILES
    expect_entries(reporter, "root layout", root, expected)
    if not caps.allocation_enabled and not caps.monitoring_enabled:
        reporter.fail("resctrl capabilities", "no allocation or monitoring ABI")
    if caps.monitoring_enabled and not monitors:
        reporter.fail("monitoring capabilities", "no monitoring resource info")
    if "stats" in entries:
        reporter.fail("stats hidden", "stats is exposed at the root")
    else:
        reporter.pass_("stats hidden")
    check_file_modes(reporter, root, monitors)

    if not caps.aet_present:
        reporter.skip("AET monitoring", "PERF_PKG_MON is not advertised")
    capacities = []
    for resource in monitors:
        aet = resource == "PERF_PKG_MON"
        start = len(reporter.results)
        resource_info = info / resource
        try:
            expect_entries(reporter, f"{resource} info", resource_info,
                           {"num_rmids", "mon_features"})
            capacity = None
            capacity_name = "discovered RMIDs" if aet else f"{resource} discovered RMIDs"
            try:
                capacity = int(read_text(resource_info / "num_rmids"))
                if capacity > 1:
                    reporter.pass_(capacity_name, str(capacity))
                    capacities.append(capacity)
                else:
                    reporter.fail(capacity_name, str(capacity))
            except CHECK_ERRORS as error:
                reporter.fail(capacity_name, str(error))
            if aet:
                caps.num_rmids = capacity
            event_lines = read_text(resource_info / "mon_features").splitlines()
            advertised = set(event_lines)
            configs = {event for event in advertised if event.endswith("_config")}
            events = advertised - configs
            caps.events[resource] = events
            caps.config_features[resource] = configs
            event_name = "discovered monitoring events" if aet else f"{resource} monitoring events"
            if (not events or len(advertised) != len(event_lines) or
                    any(not re.fullmatch(r"[A-Za-z0-9_]+", event) for event in advertised)):
                reporter.fail(event_name, "mon_features is empty or malformed")
            else:
                reporter.pass_(event_name, str(len(events)))
            mode = None
            if resource == "L3_MON" and "mbm_assign_mode" in names(resource_info):
                mode = read_mbm_assign_mode(resource_info)
                caps.mbm_assign_modes[resource] = mode
                reporter.pass_(f"{resource} assignment mode", mode)
            label = "root" if aet else f"root {resource}"
            domains = check_mon_data(reporter, root / "mon_data", events, label,
                                     f"mon_{resource[:-4]}_", resource=resource,
                                     mbm_assign_mode=mode)
            caps.domains[resource] = domains
            check_mon_configs(reporter, resource_info, resource, events, configs)
            if aet:
                check_counter_monotonicity(reporter, domains, args.counter_interval)
                if args.liveness_event in events:
                    check_counter_liveness(reporter, domains, args.liveness_event,
                                           args.liveness_interval)
                else:
                    reporter.skip("counter liveness", f"event {args.liveness_event} is unavailable")
                results = reporter.results[start:]
                caps.aet_usable = (not any(item.status == "FAIL" for item in results)
                                   and any(item.name == "counter liveness" and item.status == "PASS"
                                           for item in results))
            # L3 occupancy is a gauge, not an AET cumulative counter. Only
            # check its advertised files and syntax, not energy algorithms.
        except CHECK_ERRORS as error:
            reporter.fail(f"{resource} preflight", str(error))
    if not caps.aet_present and capacities:
        caps.num_rmids = min(capacities)
    elif caps.num_rmids is not None and caps.num_rmids > 1 and capacities:
        caps.num_rmids = min(capacities)

    # Preserve the no-mutation capacity guard even on mixed allocation roots.
    if reporter.exit_code():
        return
    if caps.allocation_enabled:
        closids = []
        for resource in allocations:
            path = info / resource / "num_closids"
            try:
                if not stat.S_ISREG(path.stat().st_mode):
                    raise TestFailure(f"{path}: expected a regular file")
                value = read_text(path)
                if not re.fullmatch(r"[0-9]+", value) or int(value) <= 1:
                    raise TestFailure(f"{path}: no usable non-root CLOSID capacity: {value!r}")
                closids.append(int(value))
            except CHECK_ERRORS as error:
                reporter.fail("discovered CLOSIDs", str(error))
        if len(closids) == len(allocations):
            caps.num_closids = min(closids)
            reporter.pass_("discovered CLOSIDs", str(caps.num_closids))


def check_schemata(reporter: Reporter, control: pathlib.Path) -> None:
    try:
        schemata = read_text(control / "schemata")
        if not schemata:
            raise TestFailure("schemata is empty")
        write_text(control / "schemata", schemata + "\n")
        if read_text(control / "schemata") != schemata:
            raise TestFailure("schemata changed after writing the existing value")
        reporter.pass_("schemata round trip")
    except CHECK_ERRORS as error:
        reporter.fail("schemata round trip", str(error))


def run_integration_checks(reporter: Reporter, root: pathlib.Path,
                           args: argparse.Namespace, caps: Capabilities) -> None:
    """Mutation boundary shared by AET, L3-only and allocation-only roots.

    Monitor checks use root mon_groups; control checks run separately, so a
    second CLOSID/RMID is not consumed merely to exercise monitor membership.
    """
    prefix = f"{args.prefix}-{os.getpid()}-{time.monotonic_ns()}"
    monitoring = caps.monitoring_enabled
    parent = root / "mon_groups" if monitoring else root
    resource = "RMID" if monitoring else "CLOSID"
    capacity = caps.num_rmids if monitoring else caps.num_closids
    assert capacity is not None and capacity > 1
    available = capacity - 1  # Root owns one ID.
    group = parent / f"{prefix}-{'mon' if monitoring else 'ctrl'}"
    expected = MONITOR_FILES if monitoring else ALLOCATION_CONTROL_FILES
    layout = "monitor-group layout" if monitoring else "control-group layout"
    owned: list[pathlib.Path] = []
    sleeper = None
    assigned = False
    try:
        check_group_reuse(reporter, parent, prefix, args.reuse_iterations, resource)
        check_parallel_groups(reporter, parent, prefix,
                              min(args.parallel_groups, available), resource)
        check_lifecycle_stress(reporter, parent, prefix,
                               min(args.lifecycle_workers, available),
                               args.lifecycle_cycles, resource)
        check_group_removal_reset(reporter, parent, root, root, prefix)
        group.mkdir()
        owned.append(group)
        expect_entries(reporter, layout, group, expected)
        check_fork_inheritance(reporter, group, root, root)
        sleeper = subprocess.Popen(["sleep", "30"], text=True)
        write_text(root / "tasks", f"{sleeper.pid}\n")
        assigned = True
        write_text(group / "tasks", f"{sleeper.pid}\n")
        if wait_for(lambda: str(sleeper.pid) in read_text(group / "tasks").splitlines()):
            reporter.pass_("task assignment")
        else:
            reporter.fail("task assignment", "assigned PID was not listed")

        if not monitoring:
            check_schemata(reporter, group)
        for monitor_resource, events in caps.events.items():
            aet = monitor_resource == "PERF_PKG_MON"
            domains = check_mon_data(reporter, group / "mon_data", events,
                                     "group" if aet else f"group {monitor_resource}",
                                     f"mon_{monitor_resource[:-4]}_", resource=monitor_resource,
                                     mbm_assign_mode=caps.mbm_assign_modes.get(monitor_resource))
            name = "group domain consistency" if aet else f"{monitor_resource} group domain consistency"
            if {domain.name for domain in domains} == {
                    domain.name for domain in caps.domains[monitor_resource]}:
                reporter.pass_(name)
            else:
                reporter.fail(name, "root and group domains differ")

        move_name = "move between monitoring groups" if monitoring else "move between control groups"
        if available >= 2:
            second = parent / f"{prefix}-move"
            second.mkdir()
            owned.append(second)
            write_text(second / "tasks", f"{sleeper.pid}\n")
            if wait_for(lambda: str(sleeper.pid) in read_text(second / "tasks").splitlines()):
                reporter.pass_(move_name)
            else:
                reporter.fail(move_name, "destination did not list PID")
            if str(sleeper.pid) not in read_text(group / "tasks").splitlines():
                reporter.pass_("source membership removal")
            else:
                reporter.fail("source membership removal", "source still listed PID")
        else:
            reporter.skip(move_name, "requires two non-root IDs")
            reporter.skip("source membership removal", "requires two non-root IDs")

        write_text(root / "tasks", f"{sleeper.pid}\n")
        if wait_for(lambda: all(str(sleeper.pid) not in read_text(path / "tasks").splitlines()
                                for path in owned)):
            reporter.pass_("root task reset")
        else:
            reporter.fail("root task reset", "TID remained in a non-root group")
        try:
            write_text(group / "tasks", str(2 ** 31 - 1))
            reporter.fail("invalid PID rejection", "write unexpectedly succeeded")
        except TestFailure as error:
            if ("No such process" in str(error) or f"Errno {errno.ESRCH}" in str(error) or
                    "Invalid argument" in str(error) or f"Errno {errno.EINVAL}" in str(error)):
                reporter.pass_("invalid PID rejection")
            else:
                reporter.fail("invalid PID rejection", str(error))
    finally:
        if sleeper is not None:
            if assigned:
                reset_task(reporter, root, sleeper.pid)
            stop_process(reporter, sleeper)
        cleanup_groups(reporter, owned, "group cleanup")

    if monitoring and caps.allocation_enabled:
        control = root / f"{prefix}-ctrl"
        control.mkdir()
        try:
            expect_entries(reporter, "control-group layout", control, CONTROL_FILES)
            check_schemata(reporter, control)
        finally:
            cleanup_groups(reporter, [control], "control-group cleanup")


def main() -> int:
    parser = argparse.ArgumentParser(description="Exercise the resctrl ABI")
    parser.add_argument("--root", type=pathlib.Path, required=True)
    parser.add_argument("--prefix", default="resctrl-build-test")
    parser.add_argument("--json-output", type=pathlib.Path)
    parser.add_argument("--reuse-iterations", type=int, default=64)
    parser.add_argument("--parallel-groups", type=int, default=32)
    parser.add_argument("--counter-interval", type=float, default=0.02)
    parser.add_argument("--lifecycle-workers", type=int, default=4)
    parser.add_argument("--lifecycle-cycles", type=int, default=16)
    parser.add_argument("--liveness-event", default="core_energy")
    parser.add_argument("--liveness-interval", type=float, default=3.0)
    parser.add_argument("--require-aet", action="store_true",
                        help="fail unless advertised AET counters pass liveness")
    args = parser.parse_args()
    reporter = Reporter("live-features")
    caps = Capabilities()
    metadata = {
        "root": str(args.root),
        "kernel": os.uname().release,
        "require_aet": args.require_aet,
        "reuse_iterations": args.reuse_iterations,
        "parallel_groups": args.parallel_groups,
        "lifecycle_workers": args.lifecycle_workers,
        "lifecycle_cycles": args.lifecycle_cycles,
        "liveness_event": args.liveness_event,
        "liveness_interval": args.liveness_interval,
    }
    try:
        root = args.root.resolve()
        metadata["root"] = str(root)
        if not args.prefix or args.prefix in {".", ".."} or "/" in args.prefix:
            raise TestFailure("prefix must be a nonempty group-name component")
        if min(args.reuse_iterations, args.parallel_groups,
               args.lifecycle_workers, args.lifecycle_cycles) < 1:
            raise TestFailure("lifecycle counts must be positive")
        if any(not math.isfinite(value) or value < 0
               for value in (args.counter_interval, args.liveness_interval)):
            raise TestFailure("counter intervals must be finite and nonnegative")
        require_root()
        require_dir(root, "resctrl-compatible root")
        discover_capabilities(reporter, root, args, caps)
        # The final required-AET verdict also covers exceptions, but an unmet
        # requirement must gate *all* mutations, not just the final exit code.
        if not reporter.exit_code() and (not args.require_aet or caps.aet_usable):
            run_integration_checks(reporter, root, args, caps)
    except CHECK_ERRORS as error:
        reporter.fail("live feature checks", str(error))
    finally:
        if args.require_aet:
            if caps.aet_present and caps.aet_usable:
                reporter.pass_("required AET", "advertised counters passed liveness")
            else:
                reporter.fail("required AET", "AET is absent, malformed, or did not pass liveness")
        metadata.update({
            "allocation_enabled": caps.allocation_enabled,
            "monitoring_enabled": caps.monitoring_enabled,
            "aet_present": caps.aet_present,
            "aet_usable": caps.aet_usable,
            "num_rmids": caps.num_rmids,
            "num_closids": caps.num_closids,
            # Keep the existing AET metadata keys; generic resources are separate.
            "events": sorted(caps.events.get("PERF_PKG_MON", set())),
            "domains": [domain.name for domain in caps.domains.get("PERF_PKG_MON", [])],
            "monitor_resources": {resource: {
                "events": sorted(events),
                "config_features": sorted(caps.config_features.get(resource, set())),
                "mbm_assign_mode": caps.mbm_assign_modes.get(resource),
                "domains": [domain.name for domain in caps.domains.get(resource, [])],
            } for resource, events in caps.events.items()},
        })
        if args.json_output:
            try:
                reporter.write_json(args.json_output, metadata)
            except CHECK_ERRORS as error:
                reporter.fail("JSON report", str(error))
    return reporter.exit_code()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except TestFailure as error:
        raise SystemExit(f"FAIL: {error}")
