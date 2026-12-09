#!/bin/bash
# SPDX-License-Identifier: GPL-2.0
# Usage: run-target.sh [--keep] <host> <out-dir> <label>...
# Tests rows built by build.sh on an Ubuntu 26.04 AET host, one at a time:
# installs the row's .debs, checks the host can boot the kernel (target.sh
# preflight), boots it once (grub-reboot), runs smoke.sh and conformance.sh
# with the default rdt= and with rdt=perf, boots back to the kernel that was
# running at the start and purges the packages unless --keep. Results go to
# <out-dir>/<label>/results{,.txt}.
# The host needs passwordless sudo and GRUB_DEFAULT=saved; the running
# kernel's entry is made the saved default. A test kernel that panics comes
# back on that default by itself (kernel.panic); one that hangs needs a power
# cycle.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
keep=0
[[ ${1:-} == --keep ]] && { keep=1; shift; }
(( $# >= 3 )) || { sed -n '3s/^# //p' "$0" >&2; exit 2; }
host=$1
out=$(cd "$2" && pwd)
shift 2
rdir=/var/tmp/resctrl-build-os-matrix

die() {
	echo "run-target.sh: $*" >&2
	exit 1
}

on() {
	ssh -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 \
		-o ServerAliveCountMax=4 "$host" "$@"
}

t() {
	on bash "$rdir/target.sh" "$@"
}

wait_new_boot() {
	local b

	for _ in $(seq 120); do
		sleep 10
		b=$(boot_id) || continue
		[[ $b != "$1" ]] && return 0
	done
	return 1
}

boot_id() {
	on cat /proc/sys/kernel/random/boot_id 2>/dev/null
}

# Not up/down polling: ssh can still answer early in a slow shutdown.
reboot_host() {
	local old

	old=$(boot_id)
	on 'sudo systemd-run --on-active=2 systemctl reboot' >/dev/null
	wait_new_boot "$old" ||
		die "$host is not back after 20 minutes; power-cycle it (it boots $home by default)"
}

log() {
	echo "$*" | tee -a "$w/results.txt"
}

prev_boot_log() {
	on 'sudo journalctl -k -b -1 --no-pager' > "$w/journal-prev-boot.txt" 2>&1 || true
}

purge() {
	if (( keep )); then
		echo "kept: $(on cat "$r/installed" | tr '\n' ' ')"
		return
	fi
	# shellcheck disable=SC2046  # one package name per line
	t remove $(on cat "$r/installed") > "$w/remove.log" 2>&1 ||
		die "$label: purge failed, see $w/remove.log"
}

home=$(on uname -r)
echo "$host: running $home"
on "mkdir -p $rdir"
tar -C "$here" -cf - target.sh | on "tar -xf - -C $rdir"
t pin-default "$home"
t after-boot "$home"

failed=0
for label in "$@"; do
	w=$out/$label
	[[ -f $w/.ok ]] || { echo "== $label: not built, FAIL"; failed=1; continue; }
	# shellcheck source=/dev/null disable=SC2153
	kver=$(. "$w/buildinfo.env" && echo "$KVER")
	r=$rdir/$label
	echo "== $label: $kver"
	# sudo: the tests leave root-owned files (python3 __pycache__).
	on "sudo rm -rf $r && mkdir -p $r"
	tar -C "$w" -cf - debs buildinfo.env | on "tar -xf - -C $r"
	# Use the runner snapshot that accompanied the row's module build, not
	# whatever the development checkout contains when the host run starts.
	tar -C "$w/src" -cf - tests/smoke.sh tests/conformance.sh tests/pytests tests/lib | on "tar -xf - -C $r"
	tar -C "$out/selftests" -cf - resctrl_tests | on "tar -xf - -C $r"
	: > "$w/results.txt"
	rm -rf "$w/results"
	log "kernel: $kver"
	if ! t install "$r" > "$w/install.log" 2>&1; then
		log "install: FAIL, see install.log"
		failed=1
		purge
		continue
	fi
	if ! t preflight "$kver" 2>&1 | tee -a "$w/results.txt"; then
		log "preflight: FAIL, not rebooting"
		failed=1
		purge
		continue
	fi
	t boot-once "$kver"
	reboot_host
	running=$(on uname -r)
	if [[ $running != "$kver" ]]; then
		log "boot: FAIL, $host came back on $running"
		failed=1
		prev_boot_log
	else
		t after-boot "$kver" 2>&1 | tee -a "$w/results.txt" || { log "after-boot: FAIL"; failed=1; }
		test_boot=$(boot_id)
		set +e
		t tests "$r" | tee -a "$w/results.txt"
		status=("${PIPESTATUS[@]}")
		rc=${status[0]}
		set -e
		if (( status[1] )); then
			log "tests: FAIL writing results.txt"
			failed=1
		fi
		if (( rc == 255 )); then
			failed=1
			wait_new_boot "$test_boot" || die "$host went away during the tests and is not back"
			log "tests: $host rebooted during the tests"
			prev_boot_log
		elif (( rc )); then
			log "tests: target.sh exit $rc"
			failed=1
		fi
		on "tar -C $r -cf - results" 2>/dev/null | tar -xmf - -C "$w" || {
			log "results: FAIL collecting artifacts"
			failed=1
		}
	fi
	[[ $(on uname -r) == "$home" ]] || reboot_host
	t after-boot "$home" || die "$host is not back on $home cleanly; stopping"
	purge
done

echo "== summary"
for label in "$@"; do
	[[ -f $out/$label/results.txt ]] && sed "s/^/$label: /" "$out/$label/results.txt"
done
exit "$failed"
