#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Unprivileged acquisition/cleanup and range checks of compat/pmt_dvsec.c.

Extracted from the pending discovery harness. Ordered kernel API mocks test
integration ownership, not upstream algorithms or real PCI/hotplug behavior.
"""

import os
import pathlib
import re
import shlex
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[2]


def declaration(source, marker):
    """Copy a complete, non-nested ABI enum/struct from the compat header."""
    start = source.index(marker)
    end = source.index("\n};", start) + len("\n};")
    return source[start:end]


class PmtCleanupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory(prefix="resctrl-build-pmt-cleanup-")
        cls.addClassCleanup(temporary.cleanup)
        directory = pathlib.Path(temporary.name)
        source = (ROOT / "compat/pmt_dvsec.c").read_text()
        # Keep the complete implementation, replacing only kernel includes.
        source = re.sub(r"^\s*#\s*include[^\n]*", "", source, flags=re.MULTILINE)
        (directory / "pmt_dvsec.c").write_text(source)
        features = (ROOT / "compat/include/linux/intel_pmt_features.h").read_text()
        vsec = (ROOT / "compat/include/linux/intel_vsec.h").read_text()
        abi = [declaration(features, "enum pmt_feature_id {")]
        abi.append(vsec[vsec.index("/* Intel DVSEC offsets */"):
                        vsec.index("struct device;")])
        abi.extend(declaration(vsec, marker) for marker in (
            "enum intel_vsec_id {", "struct oobmsm_plat_info {",
            "struct telemetry_region {", "struct pmt_feature_group {",
        ))
        (directory / "pmt_abi.h").write_text("\n\n".join(abi) + "\n")
        cls.executable = directory / "pmt_cleanup"
        harness = pathlib.Path(__file__).with_name("pmt_cleanup_harness.c")
        command = [*shlex.split(os.environ.get("CC", "cc")),
                   "-std=gnu11", "-Wall", "-Wextra", "-Werror",
                   "-Wformat=2", "-Wstrict-prototypes", f"-I{directory}",
                   str(harness), "-o", str(cls.executable)]
        result = subprocess.run(command, capture_output=True, text=True, timeout=60)
        if result.returncode:
            raise AssertionError(f"PMT harness compilation failed:\n{result.stderr}")

    def run_cases(self, case, variants=("default",)):
        for index, variant in enumerate(variants):
            with self.subTest(case=case, variant=variant):
                result = subprocess.run([str(self.executable), case, str(index)],
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_get_put_metadata_and_private_mapping_ownership(self):
        self.run_cases("lifecycle", ("energy", "perf"))

    def test_empty_discovery_does_not_allocate(self):
        self.run_cases("empty", ("no-devices", "unsupported-feature"))

    def test_unknown_guids_are_logged_once_when_nothing_is_recognized(self):
        self.run_cases("unknown", ("unknown-only", "known-for-other-feature", "mixed",
                                  "unknown-with-rejected-layout"))

    def test_group_allocation_failure_releases_discovery_maps(self):
        self.run_cases("allocation")

    def test_each_mapping_failure_unwinds_partial_acquisition(self):
        self.run_cases("mapping", ("count-table0", "count-table1", "fill-table0",
                                  "fill-data0", "fill-table1", "fill-data1"))

    def test_enumeration_drift_releases_partial_group(self):
        self.run_cases("enumeration", ("growth", "shrink", "all-disappear"))

    def test_same_access_filter_is_used_in_both_passes(self):
        self.run_cases("access", ("local", "local-bir-bits", "unknown-access"))

    def test_count_overflow_preserves_first_error_and_stops_mapping(self):
        self.run_cases("overflow")

    def test_discovery_table_bounds_before_mapping(self):
        self.run_cases("tables", ("no-entries", "short-entry", "missing-bar",
                                 "io-bar", "zero-start", "zero-length",
                                 "offset-at-end", "past-end", "physical-wrap"))

    def test_config_read_failures_never_map(self):
        self.run_cases("config", ("entries", "entry-size", "table", "dvsec-header1",
                                 "dvsec-header2", "vsec-header"))

    def test_pci_capability_walker_filters_vendor_and_id(self):
        self.run_cases("caps", ("dvsec", "vsec", "both", "non-intel-device-dvsec",
                               "wrong-dvsec-vendor", "wrong-dvsec-id",
                               "non-intel-device-vsec", "wrong-vsec-id",
                               "untrusted-device", "capability-cycle",
                               "vsec-cycle", "dvsec-cycle-then-lower-vsec"))

    def test_bar_bounds_and_physical_wrap(self):
        self.run_cases("bars")

    def test_package_from_the_devices_numa_node(self):
        self.run_cases("package", ("node-not-bus", "no-node-one-package",
                                   "no-node-bus-guess", "node-without-cpus",
                                   "mixed-package-node"))

    def test_local_entry_validation_in_both_passes(self):
        self.run_cases("local", ("valid-nonzero-index", "bir-bits", "out-of-range",
                                "unaligned-u64", "slot-offset-wrap",
                                "data-offset-wrap", "physical-wrap", "io-bar"))

    def test_barid_entry_validation_in_both_passes(self):
        self.run_cases("barid", ("valid", "missing-bar", "io-bar", "zero-start",
                                "zero-length", "offset-at-end", "past-end",
                                "unaligned-u64", "physical-wrap", "wrong-guid",
                                "zero-size", "wrong-feature", "unknown-access"))


if __name__ == "__main__":
    unittest.main()
