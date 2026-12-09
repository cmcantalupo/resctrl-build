#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Check only the local PMT fallback mappings, not upstream AET definitions."""
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def check(source):
    features = (ROOT / "compat/include/linux/intel_pmt_features.h").read_text()
    feature_enum = re.search(r"enum pmt_feature_id \{.*?\n\};", features, re.S)
    table = re.search(r"static const struct \{[^{}]*\} resctrl_compat_pmt_guids\[\] = \{.*?\n\};",
                      source, re.S)
    lookup = re.search(r"static u32 resctrl_compat_pmt_num_rmids\(.*?\n\}", source, re.S)
    if not all((feature_enum, table, lookup)):
        raise ValueError("cannot locate the real PMT feature enum, fallback table or lookup")
    harness = r'''
#include <stdint.h>
#include <stdio.h>
typedef uint32_t u32;
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
'''
    harness += feature_enum[0] + "\n" + table[0] + "\n" + lookup[0]
    harness += r'''

int main(void)
{
    const struct { u32 guid; enum pmt_feature_id feature; u32 count; } cases[] = {
        { 0x26696143, FEATURE_PER_RMID_ENERGY_TELEM, 576 },
        { 0x26557651, FEATURE_PER_RMID_PERF_TELEM, 256 },
        { 0x47903099, FEATURE_PER_RMID_ENERGY_TELEM, 256 },
        { 0x1415910a, FEATURE_PER_RMID_PERF_TELEM, 256 },
    };
    const u32 unknown[] = { 0, 0xffffffff, 0x47903098 };
    unsigned int checks = 0, failures = 0;

    for (unsigned int i = 0; i < ARRAY_SIZE(cases); i++) {
        for (int feature = FEATURE_INVALID; feature <= FEATURE_MAX + 1; feature++) {
            u32 expected = feature == cases[i].feature ? cases[i].count : 0;
            u32 actual = resctrl_compat_pmt_num_rmids(feature, cases[i].guid);

            checks++;
            if (actual != expected) {
                fprintf(stderr, "guid=0x%x feature=%d: got %u, expected %u\n",
                        cases[i].guid, feature, actual, expected);
                failures++;
            }
        }
    }
    for (unsigned int i = 0; i < ARRAY_SIZE(unknown); i++) {
        checks += 2;
        failures += resctrl_compat_pmt_num_rmids(FEATURE_PER_RMID_ENERGY_TELEM, unknown[i]) != 0;
        failures += resctrl_compat_pmt_num_rmids(FEATURE_PER_RMID_PERF_TELEM, unknown[i]) != 0;
    }
    printf("%s: %u fallback lookup cases (%u failures)\n",
           failures ? "FAIL" : "PASS", checks, failures);
    return failures != 0;
}
'''
    with tempfile.TemporaryDirectory(prefix="pmt-fallback-") as directory:
        binary = Path(directory) / "check"
        subprocess.run([*shlex.split(os.environ.get("CC", "cc")), "-std=gnu11",
                        "-Wall", "-Wextra", "-Werror", "-Wno-sign-compare",
                        "-x", "c", "-", "-o", str(binary)], input=harness,
                       text=True, check=True)
        subprocess.run([str(binary)], check=True)


if __name__ == "__main__":
    check((ROOT / "compat/pmt_dvsec.c").read_text())
