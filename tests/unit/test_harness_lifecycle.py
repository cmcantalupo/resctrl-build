#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Exercise only runner bookkeeping with allowlisted shell mocks, never a host."""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

TESTS = Path(__file__).resolve().parents[1]
HELPER = TESTS / "lib/resctrl-lifecycle.sh"


def function(path, name):
    return re.search(rf"^{name}\(\) \{{\n.*?^\}}", path.read_text(), re.M | re.S)[0]


MOCKS = r'''
mnt=/fixture-mount RESCTRL_MODNAME=fixture_module
loaded=0 mounted=0 host_mounted=0 locked=0
fail_at=none groups= fs_type=resctrl compat=
sudo() {
    [[ ${1:-} != -n ]] || shift
    printf '%s\n' "$*" >> "$trace"
    case $1 in
    mkdir) [[ $locked == 0 ]] || return 1; locked=1 ;;
    rmdir) [[ $fail_at != unlock ]] || return 1; locked=0 ;;
    umount) [[ $fail_at != umount ]] || return 1; mounted=0 ;;
    rmmod) [[ $fail_at != rmmod ]] || return 1; loaded=0 ;;
    mount) [[ $fail_at != restore ]] || return 1; host_mounted=1 ;;
    *) echo "Unexpected privileged command: $*" >&2; exit 99 ;;
    esac
}
module_loaded() { (( loaded )); }
loaded_compat_modules() { [[ $1 == /proc/kallsyms ]] || exit 99; printf '%s' "$compat"; }
mountpoint() {
    if [[ ${@: -1} == /sys/fs/resctrl ]]; then (( host_mounted ));
    else (( mounted )); fi
}
findmnt() {
    case "$*" in
    *FSTYPE*) echo "$fs_type" ;;
    *OPTIONS*) echo 'rw,relatime,cdp,mba_MBps' ;;
    *) exit 99 ;;
    esac
}
find() { printf '%s' "$groups"; }
'''


class HarnessLifecycleTests(unittest.TestCase):
    def run_shell(self, body, *, definitions=""):
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "trace"
            trace.touch()
            env = dict(os.environ, BASH_ENV="/dev/null", trace=str(trace))
            code = ("set -euo pipefail\n" + HELPER.read_text() + "\n" + MOCKS
                    + "\n" + definitions + "\n" + body)
            result = subprocess.run(["bash", "--noprofile", "--norc", "-c", code],
                                    env=env, text=True, capture_output=True, timeout=10)
            return result, trace.read_text().splitlines()

    def test_preloaded_module_is_never_unloaded(self):
        result, calls = self.run_shell('''
loaded=1
reserve_test_host && exit 98
cleanup_test_host
[[ $loaded == 1 && $locked == 0 ]]
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(c.startswith(("rmmod", "umount", "mount ")) for c in calls))

    def test_differently_named_loaded_instance_is_never_used_as_baseline(self):
        # Built with another RESCTRL_MODNAME, it would pass for the kernel's resctrl.
        result, calls = self.run_shell('''
compat=resctrl_compat
reserve_test_host && exit 98
cleanup_test_host
[[ $locked == 0 ]]
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Another resctrl-build module is loaded (resctrl_compat)", result.stderr)
        self.assertEqual(calls, ["mkdir /run/resctrl-build-tests.lock", "rmdir /run/resctrl-build-tests.lock"])

    def test_compat_instances_are_found_under_any_module_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            kallsyms = Path(tmp) / "kallsyms"
            kallsyms.write_text(
                "0000000000000000 T resctrl_cpu_detect\n"
                "0000000000000000 T resctrl_compat_check_builtin_unmounted\n"
                "0000000000000000 t resctrl_compat_check_builtin_unmounted\t[rb_alt]\n"
                "0000000000000000 T resctrl_compat_check_builtin_unmounted\t[resctrl_compat]\n"
                "0000000000000000 T older_prefix_check_builtin_unmounted\t[older]\n"
                "0000000000000000 t resctrl_compat_check_builtin_unmounted_helper\t[other]\n"
                "0000000000000000 t resctrl_compat_create_mount_point\t[rb_alt]\n")
            result = subprocess.run(["bash", "--noprofile", "--norc", "-c",
                                     HELPER.read_text() + '\nloaded_compat_modules "$1"\n', "-", str(kallsyms)],
                                    env=dict(os.environ, BASH_ENV="/dev/null"), text=True,
                                    capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split(), ["older", "rb_alt", "resctrl_compat"])

    def test_failed_reservation_does_not_touch_other_run(self):
        result, calls = self.run_shell('''
loaded=1 mounted=1 locked=1
reserve_test_host && exit 98
cleanup_test_host
[[ $loaded == 1 && $mounted == 1 && $locked == 1 ]]
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["mkdir /run/resctrl-build-tests.lock"])

    def test_preexisting_mount_is_not_cleanup_owned(self):
        result, calls = self.run_shell('''
reserve_test_host
mounted=1
cleanup_test_host
[[ $mounted == 1 ]]
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(c.startswith("umount") for c in calls))

    def test_owned_cleanup_order_and_original_mount_options(self):
        result, calls = self.run_shell('''
reserve_test_host
host_mounted=1
save_builtin_mount
host_mounted=0 remount=1
loaded=1 mounted=1 module_owned=1 mount_owned=1
cleanup_test_host
[[ $loaded == 0 && $mounted == 0 && $host_mounted == 1 && $locked == 0 ]]
cleanup_test_host
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[1:], ["umount /fixture-mount", "rmmod fixture_module",
            "mount -t resctrl -o rw,relatime,cdp,mba_MBps resctrl /sys/fs/resctrl",
            "rmdir /run/resctrl-build-tests.lock"])

    def test_failed_cleanup_retains_reservation_and_is_failure(self):
        for stage in ("umount", "rmmod", "restore", "unlock"):
            with self.subTest(stage=stage):
                result, calls = self.run_shell(f'''
reserve_test_host
loaded=1 mounted=1 module_owned=1 mount_owned=1 remount=1 restore_options=rw
fail_at={stage}
cleanup_test_host && exit 98
[[ $locked == 1 ]]
''')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("FAIL: host cleanup", result.stderr)
                if stage == "umount":
                    self.assertNotIn("rmmod fixture_module", calls)
                if stage in ("umount", "rmmod"):
                    self.assertFalse(any(c.startswith("mount ") for c in calls))

    def test_unexpected_mount_prevents_restoration(self):
        result, calls = self.run_shell('''
reserve_test_host
host_mounted=1 remount=1 restore_options=rw
cleanup_test_host && exit 98
[[ $locked == 1 && $host_mounted == 1 ]]
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(c.startswith("mount ") for c in calls))

    def test_deferred_release_keeps_reservation_until_runner_finishes(self):
        result, calls = self.run_shell('''
reserve_test_host
loaded=1 module_owned=1
cleanup_test_host keep
[[ $locked == 1 && $loaded == 0 ]]
release_test_host
[[ $locked == 0 ]]
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[-2:], ["rmmod fixture_module", "rmdir /run/resctrl-build-tests.lock"])

    def test_unsafe_baseline_is_not_unmounted(self):
        for state in ("fs_type=tmpfs", "groups=customer-group"):
            with self.subTest(state=state):
                result, calls = self.run_shell(f'''
reserve_test_host
host_mounted=1
{state}
save_builtin_mount && exit 98
cleanup_test_host
[[ $host_mounted == 1 ]]
''')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(any(c.startswith(("mount ", "umount")) for c in calls))

    def test_smoke_pass_waits_for_cleanup_and_failure_propagates(self):
        cleanup = function(TESTS / "smoke.sh", "cleanup")
        for failed in (False, True):
            with self.subTest(failed=failed):
                result, _ = self.run_shell('''
pids=() sessions=() mount_dir_owned=0 marked=0 passed=1
reserve_test_host
module_owned=1 loaded=1
''' + ("fail_at=rmmod\n" if failed else "") + '''
trap cleanup EXIT
true
''', definitions=cleanup)
                self.assertEqual(result.returncode, int(failed), result.stdout + result.stderr)
                self.assertEqual("smoke: PASS" in result.stdout, not failed)

    def test_conformance_error_trap_preserves_failure_after_cleanup(self):
        cleanup = function(TESTS / "conformance.sh", "cleanup")
        result, calls = self.run_shell('''
reserve_test_host
loaded=1 module_owned=1
trap cleanup EXIT
exit 7
''', definitions=cleanup)
        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
        self.assertIn("rmmod fixture_module", calls)
        self.assertNotIn("verdict: PASS", result.stdout)

    def test_smoke_reservation_covers_directory_and_log_cleanup(self):
        definitions = function(TESTS / "smoke.sh", "cleanup") + r'''
sudo() {
    [[ ${1:-} != -n ]] || shift
    printf '%s\n' "$*" >> "$trace"
    case "$*" in
    'mkdir /run/resctrl-build-tests.lock') locked=1 ;;
    'rmdir /fixture-mount') [[ $fail_at != directory ]] ;;
    dmesg) [[ $fail_at != logs ]] ;;
    'rmdir /run/resctrl-build-tests.lock') locked=0 ;;
    *) echo "Unexpected privileged command: $*" >&2; exit 99 ;;
    esac
}
'''
        for stage in ("none", "directory", "logs"):
            with self.subTest(stage=stage):
                result, calls = self.run_shell('''
pids=() sessions=() mount_dir_owned=1 marked=1 passed=1
out=${trace%/*} marker=fixture-marker
reserve_test_host
''' + f"fail_at={stage}\n" + '''
trap cleanup EXIT
true
''', definitions=definitions)
                failed = stage != "none"
                self.assertEqual(result.returncode, int(failed), result.stdout + result.stderr)
                self.assertEqual("smoke: PASS" in result.stdout, not failed)
                self.assertIn("rmdir /fixture-mount", calls)
                self.assertIn("dmesg", calls)
                if failed:
                    self.assertNotIn("rmdir /run/resctrl-build-tests.lock", calls)
                    self.assertIn("reservation retained", result.stderr)
                else:
                    self.assertEqual(calls[-1], "rmdir /run/resctrl-build-tests.lock")

    def test_live_entrypoints_reserve_before_mutation(self):
        for name in ("smoke.sh", "conformance.sh"):
            text = (TESTS / name).read_text()
            # Inspect top-level code only; do not execute a live entry point.
            top = text[text.index("trap cleanup EXIT"):]
            # The lifecycle helpers identify the module by the name it registers.
            self.assertLess(text.index('RESCTRL_MODNAME=$(modinfo -F name "$ko")'), text.index("trap cleanup EXIT"))
            self.assertLess(top.index("reserve_test_host"), top.index("sudo insmod"))
            self.assertIn("trap 'exit 143' TERM HUP", top)
        matrix = (TESTS / "os-matrix/run-target.sh").read_text()
        self.assertIn('tar -C "$w/src"', matrix)
        self.assertIn("tests/pytests tests/lib", matrix)

    def test_conformance_resolves_executed_binary_before_exception_scope(self):
        text = (TESTS / "conformance.sh").read_text()
        canonicalize = text[text.index('ko=$(realpath -e -- "$ko")'):
                            text.index('if [[ -n ${SELFTEST_EXCEPTIONS:-} ]]')]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "selftests").write_text("local binary")
            (root / "module.ko").write_text("module")
            (root / "bin").mkdir()
            other = root / "bin/selftests"
            other.write_text("#!/bin/sh\necho WRONG\n")
            other.chmod(0o700)
            script = ('set -eu\nko=module.ko selftests=selftests\n'
                      + canonicalize + '\nprintf "%s\\n" "$selftests" "$ko"\n')
            result = subprocess.run(["bash", "--noprofile", "--norc", "-c", script],
                                    cwd=root, env=dict(os.environ, BASH_ENV="/dev/null",
                                    PATH=str(root / "bin") + ":" + os.environ["PATH"]),
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines(),
                             [str(root / "selftests"), str(root / "module.ko")])


if __name__ == "__main__":
    unittest.main()
