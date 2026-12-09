#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Build the libFuzzer targets for compat/ code, and write their seed inputs.

    tests/fuzz/build.py OUT [--mode fuzz|coverage|replay] [--report]

fuzz      Clang with libFuzzer, AddressSanitizer and UndefinedBehaviorSanitizer:
          OUT/fuzz_<target>
coverage  Clang with libFuzzer and source-based coverage, for llvm-cov:
          OUT/fuzz_<target>-cov
replay    $CC (default cc) with replay.c instead of libFuzzer, to run saved
          inputs: OUT/fuzz_<target>-replay. --report prints each result.

Every mode writes the seeds to OUT/seeds/<target>/. The targets compile the
real compat/ sources, extracted as the unit tests in tests/unit/ do.
"""

import argparse
import os
import pathlib
import re
import shlex
import struct
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TARGETS = ("pmt_dvsec", "task_map")
# As tests/unit/test_task_map.py extracts the map code of compat/sched.c.
TASK_MAP_START = "/*\n * copy_process() makes a new task visible"
TASK_MAP_END = "/* None of these tracepoints are exported. */"
WARNINGS = ["-std=gnu11", "-g", "-Wall", "-Wextra", "-Werror", "-Wformat=2",
            "-Wstrict-prototypes", "-Wno-unused-parameter", "-Wno-unused-function"]
MODES = {
    "fuzz": ["-O1", "-fsanitize=fuzzer,address,undefined",
             "-fno-sanitize-recover=undefined"],
    "coverage": ["-O0", "-fsanitize=fuzzer", "-fprofile-instr-generate",
                 "-fcoverage-mapping"],
    "replay": ["-O1"],
}
SUFFIX = {"fuzz": "", "coverage": "-cov", "replay": "-replay"}


def declaration(source, marker):
    """Copy a complete, non-nested ABI enum/struct, as tests/unit/test_pmt_cleanup.py does."""
    start = source.index(marker)
    end = source.index("\n};", start) + len("\n};")
    return source[start:end]


def generate(directory):
    """The compat sources and ABI declarations that the targets include."""
    directory.mkdir(parents=True, exist_ok=True)
    source = (ROOT / "compat/pmt_dvsec.c").read_text()
    source = re.sub(r"^\s*#\s*include[^\n]*", "", source, flags=re.MULTILINE)
    (directory / "pmt_dvsec.c").write_text(source)
    features = (ROOT / "compat/include/linux/intel_pmt_features.h").read_text()
    vsec = (ROOT / "compat/include/linux/intel_vsec.h").read_text()
    abi = [declaration(features, "enum pmt_feature_id {")]
    abi.append(vsec[vsec.index("/* Intel DVSEC offsets */"):vsec.index("struct device;")])
    abi.extend(declaration(vsec, marker) for marker in (
        "enum intel_vsec_id {", "struct oobmsm_plat_info {",
        "struct telemetry_region {", "struct pmt_feature_group {",
    ))
    (directory / "pmt_abi.h").write_text("\n\n".join(abi) + "\n")
    source = (ROOT / "compat/sched.c").read_text()
    (directory / "task_map.c").write_text(
        source[source.index(TASK_MAP_START):source.index(TASK_MAP_END)])


def pmt_device(caps, bars, mem, intel=True, bus=0):
    """One device in the input layout of fuzz_pmt_dvsec.c."""
    out = bytes([(0 if intel else 1) | len(caps) << 1, bus, 0])
    for flags, start, length in list(bars) + [(0, 0, 0)] * (6 - len(bars)):
        out += bytes([flags]) + struct.pack("<QI", start, length)
    for dvsec, pos, entries, table in caps:
        config = struct.pack("<IIHBBI", 0, 0x8086 if dvsec else 2, 2 if dvsec else 0,
                             entries, 4, table)
        out += bytes([1 if dvsec else 0]) + struct.pack("<H", (pos - 0x100) // 4) + config
    assert len(mem) % 16 == 0 and len(mem) < 4096
    return out + bytes([len(mem) // 16]) + mem


def pmt_seeds():
    """Discovery fixtures like those of tests/unit/pmt_cleanup_harness.c."""
    seeds = {}
    energy = (9240, 0x26696143)
    perf = (32280, 0x26557651)
    dmr = (9240, 0x47903099)
    for name, perf_feature, (size, guid), access, offset, dvsec, devices in (
            ("cwf-energy-barid", False, energy, 2, 0x200 | 1, True, 2),
            ("cwf-perf-barid", True, perf, 2, 0x200 | 1, True, 2),
            ("cwf-energy-vsec", False, energy, 2, 0x200 | 1, False, 1),
            ("cwf-energy-local", False, energy, 3, 0x10, True, 1),
            ("dmr-energy-barid", False, dmr, 2, 0x200 | 1, True, 1),
            ("unknown-guid", False, (9240, 0x12345678), 2, 0x200 | 1, True, 1)):
        mem = bytearray(0x110)
        struct.pack_into("<III", mem, 0x100, size << 10 | access, guid, offset)
        out = bytes([int(perf_feature) | (devices - 1) << 1, 0, 0, 0])
        for index in range(devices):
            base = 0x100000 + index * 0x1000000
            bars = [(1, base, 0x20000), (1, base + 0x100000, 0x20000)]
            out += pmt_device([(dvsec, 0x100, 1, 0x100)], bars, bytes(mem),
                              bus=0x80 * index)
        seeds[name] = out
    # Starts near the top of the address space: one that maps, and one each
    # for the overflows that resctrl_compat_pmt_bar_address() rejects, of
    # adding the BAR start to the table offset and of adding the size to it.
    # The discovery table still lives in the first BAR of the device.
    mem = bytearray(0x110)
    struct.pack_into("<III", mem, 0x100, energy[0] << 10 | 2, energy[1],
                     0x200 | 1)
    for name, start in (("high-bar", 0xfffffffffff00000),
                        ("bar-start-overflow", 0xffffffffffffff00),
                        ("bar-end-overflow", 0xfffffffffffffc00)):
        out = bytes([0, 0, 0, 0])
        out += pmt_device([(True, 0x100, 1, 0x100)],
                          [(1, 0x100000, 0x20000), (1, start, 0x20000)],
                          bytes(mem))
        seeds[name] = out
    return seeds


def task_map_seeds():
    """Operation sequences in the input layout of fuzz_task_map.c."""
    SET, REAPED, ZOMBIE_AT, RESERVE, FORK, EXIT, ZOMBIE, FREE, FAIL_ATOMIC, FAIL_KERNEL, \
        LINK, NEWTASK, WAKE, TASKS_WRITE, RESERVE_REAPED = range(15)
    sequences = {
        "set-fork-exit-reap": [(SET, 0, 0x1b), (FORK, 0, 4), (EXIT, 0, 0), (ZOMBIE, 0, 0),
                               (FREE, 0, 0), (FORK, 4, 0), (SET, 0, 0x05)],
        "reserve-then-store-without-memory": [(RESERVE, 1, 0), (FAIL_ATOMIC, 0, 1),
                                              (SET, 1, 0x0f), (SET, 2, 0x0f),
                                              (FAIL_KERNEL, 0, 1), (RESERVE, 2, 0)],
        "interleaved-stores": [(SET, 2, 0x09), (REAPED, 2, 0x0a), (FORK, 3, 2),
                               (ZOMBIE_AT, 2, 0x0b), (FREE, 2, 0)],
        "zombie-setter": [(SET, 3, 0x11), (ZOMBIE, 3, 0), (SET, 3, 0x12), (RESERVE, 3, 0),
                          (FREE, 3, 0), (FORK, 0, 3)],
        # A tasks write between linking a child and task_newtask is kept: into a
        # group, into the default group, and when the parent moves after it.
        "new-task-moves": [(SET, 0, 0x1b), (LINK, 0, 4), (TASKS_WRITE, 4, 0x0a),
                           (FAIL_ATOMIC, 0, 3), (NEWTASK, 4, 0), (WAKE, 4, 0),
                           (FAIL_ATOMIC, 0, 0), (LINK, 0, 5), (TASKS_WRITE, 5, 0x00),
                           (NEWTASK, 5, 0), (LINK, 0, 6), (TASKS_WRITE, 6, 0x1b),
                           (SET, 0, 0x09), (NEWTASK, 6, 0), (TASKS_WRITE, 4, 0x0c),
                           (EXIT, 4, 0), (ZOMBIE, 4, 0), (FREE, 4, 0)],
        # Records after task_newtask, a failed record reservation, and tasks
        # reaped while their map slot or record slot is reserved.
        "new-task-reservations": [(SET, 1, 0x0d), (LINK, 1, 4), (NEWTASK, 4, 0),
                                  (TASKS_WRITE, 4, 0x0e), (FAIL_KERNEL, 0, 2),
                                  (LINK, 1, 5), (TASKS_WRITE, 5, 0x0f),
                                  (FAIL_KERNEL, 0, 0), (RESERVE_REAPED, 5, 1),
                                  (LINK, 1, 6), (RESERVE_REAPED, 6, 0),
                                  (RESERVE_REAPED, 2, 0)],
    }
    return {name: bytes(b for record in ops for b in record)
            for name, ops in sequences.items()}


def write_seeds(out):
    for target, seeds in (("pmt_dvsec", pmt_seeds()), ("task_map", task_map_seeds())):
        directory = out / "seeds" / target
        directory.mkdir(parents=True, exist_ok=True)
        for name, data in seeds.items():
            (directory / name).write_bytes(data)


def build(out, mode, report=False):
    generated = out / "gen"
    generate(generated)
    if mode == "replay":
        compiler = shlex.split(os.environ.get("CC", "cc"))
    else:
        compiler = shlex.split(os.environ.get("CLANG", "clang"))
    built = []
    for target in TARGETS:
        executable = out / f"fuzz_{target}{SUFFIX[mode]}"
        command = [*compiler, *WARNINGS, *MODES[mode], f"-I{generated}",
                   str(HERE / f"fuzz_{target}.c")]
        if mode == "replay":
            command.append(str(HERE / "replay.c"))
            if report:
                command.append("-DFUZZ_REPORT")
        command += ["-o", str(executable)]
        subprocess.run(command, check=True, timeout=300)
        built.append(executable)
    write_seeds(out)
    return built


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", type=pathlib.Path)
    parser.add_argument("--mode", choices=sorted(MODES), default="fuzz")
    parser.add_argument("--report", action="store_true",
                        help="replay mode: print each input's result")
    args = parser.parse_args()
    for executable in build(args.out.resolve(), args.mode, args.report):
        print(executable)
    return 0


if __name__ == "__main__":
    sys.exit(main())
