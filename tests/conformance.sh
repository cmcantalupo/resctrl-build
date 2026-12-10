#!/bin/bash
# SPDX-License-Identifier: GPL-2.0
# Usage: conformance.sh <module.ko> <resctrl_tests> [insmod args, e.g. rdt=perf]
# Phase 4, run on the target as a user with passwordless sudo. Runs the kernel
# resctrl selftests (built by build-selftests.sh), a normalized tree snapshot
# and the behavioural suite, first against the kernel's resctrl, then against
# the module, each mounted at /sys/fs/resctrl, and compares the results.
# The verdict is the module's own results plus parity with the kernel's;
# the kernel's own failures are reported but do not gate.
# PYTESTS: directory with tree_snapshot.py, compare_trees.py, test_features.py,
# check_results.py and common.py (default tests/pytests).
# REQUIRE_AET=1: required module capability, never SKIP.
# SELFTEST_EXCEPTIONS: optional artifact/kernel/expiry-scoped legacy waiver JSON.
# Results go to OUT; resctrl-* files are the kernel's, resctrl-build-* the module's.
set -euo pipefail

ko=$1 selftests=$2
shift 2
here=$(cd "$(dirname "$0")" && pwd)
# shellcheck source-path=SCRIPTDIR source=lib/resctrl-lifecycle.sh
source "$here/lib/resctrl-lifecycle.sh"
py=${PYTESTS:-$(dirname "$0")/pytests}
out=${OUT:-/tmp/resctrl-build-conformance}
mnt=/sys/fs/resctrl
failures=()
# New selftests include the iMC fix: no implicit MBM/MBA waivers.
# Historical exceptions must identify the exact artifacts, kernel and expiry.
known_selftest_failures=()
# Upstream ABI that distribution kernels' resctrl often lacks: AET and MBM
# counter assignment.
allowed_extra=(--allow-extra 'info/PERF_PKG_MON*' --allow-extra 'mon_data/mon_PERF_PKG_*'
	--allow-extra info/L3_MON/mbm_assign_mode)
mkdir -p "$out"

fail() {
	echo "FAIL: $*" >&2
	exit 1
}

# shellcheck disable=SC2317,SC2329  # invoked by the EXIT trap
cleanup() {
	local rc=$?
	trap - EXIT
	set +e
	cleanup_test_host release || rc=1
	(( rc == 0 )) || echo '== verdict: FAIL: runner or host cleanup'
	exit "$rc"
}

# The kernel's resctrl is the parity baseline; only the module's results gate.
gate() {
	[[ $1 == resctrl ]] || failures+=("$*")
}

# check <label> <kind> <report> <check_results.py args>...
check() {
	local label=$1 kind=$2
	shift 2
	python3 "$py/check_results.py" "$kind" "$@" | sed "s/^/$label /" || gate "$label" "$kind"
}

verdict() {
	local list

	# Restoration is part of the verdict, not a best-effort post-PASS trap.
	cleanup_test_host release || failures+=("host cleanup")
	trap - EXIT
	if (( ${#failures[@]} )); then
		printf -v list '%s, ' "${failures[@]}"
		echo "== verdict: FAIL: ${list%, }"
		exit 1
	fi
	echo "== verdict: PASS (see SKIPs and known failures above)"
	exit 0
}

# One suite run against a filesystem type. The selftests mount it themselves.
# Output files belong to the calling user, so redirects stay outside sudo.
# shellcheck disable=SC2024
run_suites() {
	local label=$1 fstype=$2 runner_rc
	local -a requirements=() feature_args=() exceptions=()
	if [[ $label != resctrl ]]; then
		requirements=(--require-pass)
		[[ ${REQUIRE_AET:-0} == 1 ]] && feature_args=(--require-aet)
		exceptions=("${known_selftest_failures[@]}")
	fi

	# Do not mistake a previous completed JSON report for a crashed runner.
	rm -f "$out/$label-features.json" "$out/$label-tree.json"

	echo "== $label: selftests"
	# The initially empty path is reserved for this invocation. Selftests mount
	# it themselves, including on failure, so cleanup must own that attempt.
	mountpoint -q "$mnt" && fail "unexpected mount before $label selftests"
	mount_owned=1
	sudo env RESCTRL_FSTYPE="$fstype" "$selftests" > "$out/$label-selftests.txt" 2>&1 && runner_rc=0 || runner_rc=$?
	check "$label" selftests "$out/$label-selftests.txt" --exit-code "$runner_rc" \
		"${requirements[@]}" "${exceptions[@]}"
	if mountpoint -q "$mnt"; then
		# E.g. another shell with its working directory inside; keep who held it.
		{ sudo fuser -vm "$mnt"; sudo lsof +f -- "$mnt"; } > "$out/$label-busy.txt" 2>&1 || true
		sleep 5
		unmount_test || fail "$label selftests left $mnt mounted and busy, see $out/$label-busy.txt"
		echo "$label selftests left $mnt mounted; unmounted 5 s later, see $out/$label-busy.txt"
	fi
	mount_owned=0

	sudo mount -t "$fstype" "$fstype" "$mnt"
	mount_owned=1
	echo "== $label: tree snapshot"
	sudo python3 "$py/tree_snapshot.py" --read-stable-values "$mnt" "$out/$label-tree.json" ||
		gate "$label" tree snapshot
	echo "== $label: behavioural suite"
	sudo python3 "$py/test_features.py" --root "$mnt" \
		"${feature_args[@]}" --json-output "$out/$label-features.json" > "$out/$label-features.txt" 2>&1 && runner_rc=0 || runner_rc=$?
	feature_args=()
	if [[ $label != resctrl && ${REQUIRE_AET:-0} == 1 ]]; then
		feature_args=(--require-feature 'required AET')
	fi
	check "$label" features "$out/$label-features.json" --exit-code "$runner_rc" \
		"${requirements[@]}" "${feature_args[@]}"
	unmount_test || fail "$label unmount failed"
}

# Status per test name; details (counts, values) differ between runs.
selftest_status() {
	sed -nE 's/^(ok|not ok) [0-9]+ (# SKIP )?/\1 \2/p' "$1"
}

feature_status() {
	grep -E '^(PASS|FAIL|SKIP): ' "$1" | cut -d: -f1,2 || true
}

[[ ${REQUIRE_AET:-0} == 0 || ${REQUIRE_AET} == 1 ]] || fail "REQUIRE_AET must be 0 or 1"
[[ -f $ko && -x $selftests ]] || fail 'module or selftests binary missing'
# Execute exactly the file whose bytes are scoped by an exception, not a
# same-named PATH candidate selected later by sudo/env.
ko=$(realpath -e -- "$ko")
selftests=$(realpath -e -- "$selftests")
if [[ -n ${SELFTEST_EXCEPTIONS:-} ]]; then
	known_selftest_failures=(--exceptions "$SELFTEST_EXCEPTIONS" --selftests-binary "$selftests" --module "$ko")
fi
# lsmod, rmmod and the host reservation check use the name the module registers.
RESCTRL_MODNAME=$(modinfo -F name "$ko") || fail "cannot read $ko"
[[ -n $RESCTRL_MODNAME ]] || fail "no module name in $ko"
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
reserve_test_host || fail 'host reservation/preflight failed'
save_builtin_mount || fail 'unsafe baseline mount'
if [[ -n $restore_options ]]; then
	sudo umount "$mnt"
	remount=1
fi

# Some kernels (Azure Linux, Amazon Linux) have no resctrl to compare with.
ref=0
grep -qw resctrl /proc/filesystems && ref=1
(( ref )) && run_suites resctrl resctrl
sudo insmod "$ko" "$@"
module_owned=1
# The module registers as "resctrl" while loaded.
run_suites resctrl-build resctrl
unload_test_module || fail 'module unload failed'

if (( !ref )); then
	echo "== no resctrl in the kernel: $RESCTRL_MODNAME alone"
	grep -E '^# Totals' "$out/resctrl-build-selftests.txt" || true
	feature_status "$out/resctrl-build-features.txt" | cut -d: -f1 | sort | uniq -c | tr -s ' \n' ' '
	echo
	verdict
fi

echo "== selftests (kernel resctrl vs $RESCTRL_MODNAME)"
grep -E '^# Totals' "$out/resctrl-selftests.txt" "$out/resctrl-build-selftests.txt" || true
if diff <(selftest_status "$out/resctrl-selftests.txt") \
	<(selftest_status "$out/resctrl-build-selftests.txt") > "$out/selftests.diff"; then
	echo "selftests: same result for every test"
else
	echo "selftests: results differ:"
	cat "$out/selftests.diff"
	# A module PASS replacing a host failure/skip is an improvement. Preserve
	# host PASSes; the module's own strict report check gates its failures.
	lost=$(LC_ALL=C comm -23 \
		<(selftest_status "$out/resctrl-selftests.txt" | grep '^ok ' | grep -v '^ok #' | LC_ALL=C sort) \
		<(selftest_status "$out/resctrl-build-selftests.txt" | grep '^ok ' | grep -v '^ok #' | LC_ALL=C sort))
	if [[ -n $lost ]]; then
		echo "selftests: kernel PASSes lost: $lost"
		failures+=("selftest parity")
	fi
fi

echo "== tree snapshot"
(cd "$py" && python3 compare_trees.py "${allowed_extra[@]}" \
	"$out/resctrl-tree.json" "$out/resctrl-build-tree.json") || failures+=("tree parity")

echo "== behavioural suite"
for l in resctrl resctrl-build; do
	printf '%-13s %s\n' "$l" "$(feature_status "$out/$l-features.txt" | cut -d: -f1 | sort | uniq -c | tr -s ' \n' ' ')"
done
if diff <(feature_status "$out/resctrl-features.txt") \
	<(feature_status "$out/resctrl-build-features.txt") > "$out/features.diff"; then
	echo "behavioural suite: same result for every check"
else
	echo "behavioural suite: results differ:"
	cat "$out/features.diff"
fi
# The kernel's resctrl may lack what the suite checks (AET); keep its PASSes.
lost=$(LC_ALL=C comm -23 <(feature_status "$out/resctrl-features.txt" | grep '^PASS:' | LC_ALL=C sort) \
	<(feature_status "$out/resctrl-build-features.txt" | grep '^PASS:' | LC_ALL=C sort))
if [[ -n $lost ]]; then
	echo "behavioural suite: kernel PASSes lost:"
	echo "$lost"
	failures+=("behavioural parity")
fi

verdict
