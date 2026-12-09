#!/bin/bash
# SPDX-License-Identifier: GPL-2.0
# Usage: smoke.sh <module.ko> [insmod args, e.g. rdt=perf]
# Smoke test, run on the target as a user with passwordless sudo. CPU=<n>
# picks the CPU that runs the test tasks (default 7).
# If the kernel's resctrl is mounted at /sys/fs/resctrl, its layout is saved
# as the reference, it is unmounted for the test, and remounted afterwards
# only if the module unloaded cleanly.
set -euo pipefail

ko=$1; shift
here=$(cd "$(dirname "$0")" && pwd)
# shellcheck source-path=SCRIPTDIR source=lib/resctrl-lifecycle.sh
source "$here/lib/resctrl-lifecycle.sh"
mnt=/run/resctrl-build
out=${OUT:-/tmp/resctrl-build-smoke}
cpu=${CPU:-7}
marker=resctrl-build-smoke-$(date +%s)
passed=0
marked=0
mount_dir_owned=0
pids=()
sessions=()
mkdir -p "$out"

fail() {
	echo "FAIL: $*" >&2
	exit 1
}

# IA32_PQR_ASSOC of whatever runs on $cpu, as "closid rmid".
pqr() {
	local v

	v=$(sudo dd if="/dev/cpu/$cpu/msr" bs=8 count=1 iflag=skip_bytes \
		skip=$((0xc8f)) status=none | od -An -tu8 | tr -d ' ')
	echo "$((v >> 32)) $((v & 0xffffffff))"
}

# Retries: a kworker may briefly run on $cpu instead of the test task.
expect_pqr() {
	local got

	for _ in 1 2 3 4 5; do
		got=$(pqr)
		[[ $got == "$1 $2" ]] && { echo "ok: $3 (closid $1, rmid $2)"; return; }
		sleep 0.2
	done
	fail "$3: PQR_ASSOC on CPU $cpu is closid/rmid '$got', expected '$1 $2'"
}

dump() {
	(cd "$1" && {
		find info -type f | sort | while read -r f; do
			printf '== %s\n' "$f"; cat "$f" 2>&1 || true
		done
		for f in schemata size mode cpus_list; do
			printf '== %s\n' "$f"; cat "$f" 2>&1 || true
		done
		if [[ -d mon_data ]]; then
			find mon_data -type f | sort | sed 's/^/== /'
		fi
	})
}

cleanup() {
	local rc=$? pid cleanup_rc=0
	trap - EXIT
	set +e
	for pid in "${sessions[@]}"; do
		kill -KILL -- "-$pid" 2>/dev/null
	done
	for pid in "${pids[@]}"; do
		if kill -0 "$pid" 2>/dev/null; then
			kill -KILL "$pid" 2>/dev/null || cleanup_rc=1
		fi
	done
	wait 2>/dev/null
	cleanup_test_host keep || cleanup_rc=1
	if (( mount_dir_owned && !mount_owned )); then
		sudo -n rmdir "$mnt" || cleanup_rc=1
	fi
	if (( marked )); then
		sudo -n dmesg | sed -n "/$marker/,\$p" > "$out/dmesg.txt" || cleanup_rc=1
		echo "dmesg: $out/dmesg.txt"
	fi
	if (( !cleanup_rc )); then
		release_test_host || cleanup_rc=1
	fi
	if (( cleanup_rc )); then
		echo "FAIL: cleanup incomplete; reservation retained at $test_lock" >&2
		rc=1
	fi
	if (( rc == 0 && passed )); then
		echo 'smoke: PASS'
	else
		echo 'smoke: FAIL (runner or cleanup)' >&2
		rc=1
	fi
	exit "$rc"
}

[[ -f $ko ]] || fail 'module binary missing'
ko=$(realpath -e -- "$ko")
# lsmod, rmmod and the host reservation check use the name the module registers.
RESCTRL_MODNAME=$(modinfo -F name "$ko") || fail "cannot read $ko"
[[ -n $RESCTRL_MODNAME ]] || fail "no module name in $ko"
[[ $cpu =~ ^[0-9]+$ ]] || fail 'CPU must be a nonnegative integer'
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
reserve_test_host || fail 'host reservation/preflight failed'
mountpoint -q "$mnt" && fail "$mnt is already mounted; refusing to touch it"
save_builtin_mount || fail 'unsafe baseline mount'
rm -f "$out/builtin.txt" "$out/layout.diff"
echo "$marker" | sudo tee /dev/kmsg >/dev/null
marked=1
has_type=0
grep -qw resctrl /proc/filesystems && has_type=1

if [[ -n $restore_options ]]; then
	dump /sys/fs/resctrl > "$out/builtin.txt"
	if sudo insmod "$ko" "$@" 2>/dev/null; then
		module_owned=1
		fail "loaded while the kernel's resctrl is mounted"
	fi
	grep -qw resctrl /proc/filesystems || fail "the kernel's resctrl type is gone after a refused load"
	echo "ok: load refused while the kernel's resctrl is mounted"
	sudo umount /sys/fs/resctrl
	remount=1
fi

sudo insmod "$ko" "$@"
module_owned=1
if [[ ! -e $mnt ]]; then
	sudo mkdir "$mnt"
	mount_dir_owned=1
fi
sudo mount -t resctrl resctrl "$mnt"
mount_owned=1
grep " $mnt " /proc/self/mountinfo
[[ $(lsmod | awk -v name="$RESCTRL_MODNAME" '$1 == name { print $3 }') == 1 ]] ||
	fail "mount -t resctrl did not mount $RESCTRL_MODNAME"
echo "ok: mount -t resctrl mounts $RESCTRL_MODNAME"

dump "$mnt" > "$out/resctrl-build.txt"
if [[ -f $out/builtin.txt ]]; then
	diff -u "$out/builtin.txt" "$out/resctrl-build.txt" > "$out/layout.diff" && echo "layout: identical" ||
		echo "layout: differs, see $out/layout.diff"
fi

for f in "$mnt"/mon_data/*/*; do
	[[ -e $f ]] || continue
	a=$(sudo cat "$f"); sleep 1; b=$(sudo cat "$f")
	printf '%-40s %s -> %s\n' "${f#"$mnt"/}" "$a" "$b"
done

groups=("$mnt/smoke_ctrl")
[[ -d $mnt/mon_groups ]] && groups+=("$mnt/mon_groups/smoke_mon")
sudo mkdir "${groups[@]}"
cat "$mnt/info/last_cmd_status"
for g in "${groups[@]}"; do
	for f in "$g"/mon_data/*/core_energy "$g"/mon_data/*/llc_occupancy; do
		[[ -e $f ]] && printf '%-50s %s\n' "${f#"$mnt"/}" "$(sudo cat "$f")"
	done
done
echo "smoke_ctrl schemata:"; cat "$mnt/smoke_ctrl/schemata"
sudo rmdir "${groups[@]}"
unmount_test || fail 'unmount failed'

# Task moves, checked in IA32_PQR_ASSOC against the debug hw ids.
[[ -e /dev/cpu/$cpu/msr ]] || sudo modprobe msr
sudo mount -t resctrl -o debug resctrl "$mnt"
mount_owned=1
ctrl=$mnt/smoke_ctrl
mon=
sudo mkdir "$ctrl"
if [[ -d $mnt/mon_groups ]]; then
	mon=$mnt/mon_groups/smoke_mon
	sudo mkdir "$mon"
fi
energy=$mon/mon_data/mon_PERF_PKG_00/core_energy

# The parent spins on $cpu, then forks a spinning child.
# shellcheck disable=SC2016  # expanded by the child shell
setsid taskset -c "$cpu" bash -c 'e=$((SECONDS + 4)); while ((SECONDS < e)); do :; done
	sha256sum /dev/zero & wait' &
parent=$!
pids+=("$parent")
sessions+=("$parent")
if [[ -n $mon ]]; then
	echo "$parent" | sudo tee "$mon/tasks" >/dev/null
	expect_pqr 0 "$(cat "$mon/mon_hw_id")" "task moved into a mon group"
	[[ -e $energy ]] && e0=$(cat "$energy")
fi
child=
for _ in $(seq 1 20); do
	child=$(pgrep -P "$parent" sha256sum || true)
	[[ -n $child ]] && break
	sleep 0.5
done
[[ -n $child ]] || fail "the test parent did not fork"
pids+=("$child")
sleep 1
if [[ -n $mon ]]; then
	grep -qx "$child" "$mon/tasks" || fail "child $child is not in the parent's mon group"
	expect_pqr 0 "$(cat "$mon/mon_hw_id")" "forked child inherits the group"
	if [[ -e $energy ]]; then
		e1=$(cat "$energy")
		awk -v a="$e0" -v b="$e1" 'BEGIN { exit !(b - a > 0.5) }' ||
			fail "group core_energy only went $e0 -> $e1"
		echo "ok: group core_energy $e0 -> $e1"
	fi
fi
echo "$child" | sudo tee "$ctrl/tasks" >/dev/null
rmid=0
[[ -n $mon ]] && rmid=$(cat "$ctrl/mon_hw_id")
expect_pqr "$(cat "$ctrl/ctrl_hw_id")" "$rmid" "task moved into a ctrl group"
sudo rmdir "$ctrl"
grep -qx "$child" "$mnt/tasks" || fail "child $child did not return to the default group"
expect_pqr 0 0 "ctrl group removed with its task"
kill "${pids[@]}"
wait 2>/dev/null || true
pids=()
sessions=()

# 1001 threads and fork/exit churn in a group, then remove it with them inside.
if [[ -n $mon ]]; then
	setsid python3 -c 'import threading, time
for _ in range(1000):
    threading.Thread(target=time.sleep, args=(120,), daemon=True).start()
time.sleep(120)' &
	many=$!
	pids+=("$many")
	sessions+=("$many")
	sleep 2
	tids() { find "/proc/$many/task" -mindepth 1 -maxdepth 1 -printf '%f\n'; }
	# Each write must stay under a page.
	tids | xargs -n 200 | tr ' ' , | while read -r l; do
		echo "$l" | sudo tee "$mon/tasks" >/dev/null
	done
	n=$(grep -cxFf <(tids) "$mon/tasks" || true)
	(( n == 1001 )) || fail "$n of 1001 threads are in the mon group"
	echo "ok: 1001 threads moved into a mon group"
	# shellcheck disable=SC2016  # expanded by the child shell
	setsid bash -c 'for _ in $(seq 2000); do /bin/true; done' &
	churn=$!
	pids+=("$churn")
	sessions+=("$churn")
	echo "$churn" | sudo tee "$mon/tasks" >/dev/null
	wait "$churn"
	# It has been reaped: do not retain a PID/session that can be reused.
	pids=("$many")
	sessions=("$many")
	echo "ok: 2000 fork/exit cycles inside the mon group"
	sudo rmdir "$mon"
	mon=
	n=$(grep -cxFf <(tids) "$mnt/tasks" || true)
	(( n == 1001 )) || fail "$n of 1001 threads returned to the default group"
	echo "ok: mon group removed with 1001 threads inside"
	kill "$many"
	wait 2>/dev/null || true
	pids=()
	sessions=()
fi
[[ -n $mon ]] && sudo rmdir "$mon"
unmount_test || fail 'unmount failed'

lsmod | grep "^$RESCTRL_MODNAME "
unload_test_module || fail 'module unload failed'
expect_pqr 0 0 "PQR_ASSOC after unload"
if (( has_type )); then
	grep -qw resctrl /proc/filesystems || fail "the kernel's resctrl type was not restored"
	echo "ok: the kernel's resctrl type is back after unload"
fi
passed=1
