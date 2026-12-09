#!/bin/bash
# SPDX-License-Identifier: GPL-2.0
# Shared by the live runners only. Never source this to perform live tests in CI.
# An exclusive directory reserves the host across both runners, including
# restoration. A crash deliberately leaves it for an operator to investigate.
# The sourcing runner sets RESCTRL_MODNAME to the name of the module it loads.
test_lock=/run/resctrl-build-tests.lock
test_lock_owned=0
module_owned=0
mount_owned=0
remount=0
restore_options=

module_loaded() {
	lsmod | awk -v name="${RESCTRL_MODNAME:?}" '$1 == name { found = 1 } END { exit !found }'
}

# loaded_compat_modules <kallsyms>: every loaded module built by resctrl-build,
# whatever RESCTRL_MODNAME it was built with, since compat code names do not
# depend on it. Any prefix: earlier builds used another.
loaded_compat_modules() {
	awk '$3 ~ /^[a-z_]+_check_builtin_unmounted$/ && $4 ~ /^\[.+\]$/ {
		print substr($4, 2, length($4) - 2) }' "$1" | sort -u
}

reserve_test_host() {
	local others

	sudo -n mkdir "$test_lock" || {
		echo "Cannot reserve host ($test_lock); check for another run or incomplete cleanup" >&2
		return 1
	}
	test_lock_owned=1
	if module_loaded; then
		echo "$RESCTRL_MODNAME is already loaded; refusing to touch it" >&2
		return 1
	fi
	# Another instance would pass for the kernel's own resctrl in the baseline.
	others=$(loaded_compat_modules /proc/kallsyms) || return 1
	if [[ -n $others ]]; then
		echo "Another resctrl-build module is loaded (${others//$'\n'/ }); refusing to test beside it" >&2
		return 1
	fi
}

unmount_test() {
	(( mount_owned )) || return 0
	# The sourcing runner sets mnt to its own test mount point.
	if mountpoint -q "${mnt:?}"; then
		sudo -n umount "$mnt" || return 1
	fi
	mount_owned=0
}

unload_test_module() {
	(( module_owned )) || return 0
	if module_loaded; then
		sudo -n rmmod "$RESCTRL_MODNAME" || return 1
	fi
	module_owned=0
}

release_test_host() {
	(( test_lock_owned )) || return 0
	sudo -n rmdir "$test_lock" || return 1
	test_lock_owned=0
}

cleanup_test_host() {
	local rc=0
	unmount_test || rc=1
	if (( !mount_owned )); then
		unload_test_module || rc=1
	fi
	if (( remount )); then
		if (( module_owned )) || module_loaded || mountpoint -q /sys/fs/resctrl; then
			echo 'Cannot safely restore the original resctrl mount' >&2
			rc=1
		elif sudo -n mount -t resctrl -o "$restore_options" resctrl /sys/fs/resctrl; then
			remount=0
			echo 'kernel resctrl remounted with its original options'
		else
			rc=1
		fi
	fi
	# Smoke still has its temporary directory and log collection to finish.
	if [[ ${1:-release} == release ]] && (( !rc )); then
		release_test_host || rc=1
	fi
	if (( rc )); then
		echo "FAIL: host cleanup; reservation retained at $test_lock for recovery" >&2
	fi
	return "$rc"
}

# Preserve options before touching the host mount. A foreign filesystem or
# existing groups is not ours to remove. The caller holds the host reservation.
save_builtin_mount() {
	local existing type
	mountpoint -q /sys/fs/resctrl || return 0
	type=$(findmnt -rn -o FSTYPE --mountpoint /sys/fs/resctrl) || return 1
	[[ $type == resctrl ]] || { echo "Foreign mount at /sys/fs/resctrl: $type" >&2; return 1; }
	existing=$(find /sys/fs/resctrl -mindepth 1 -maxdepth 1 -type d \
		! -name info ! -name mon_data ! -name mon_groups) || return 1
	if [[ -d /sys/fs/resctrl/mon_groups ]]; then
		existing+=$(find /sys/fs/resctrl/mon_groups -mindepth 1 -maxdepth 1) || return 1
	fi
	[[ -z $existing ]] || { echo "The kernel's resctrl has groups; refusing to unmount it" >&2; return 1; }
	restore_options=$(findmnt -rn -o OPTIONS --mountpoint /sys/fs/resctrl) || return 1
	[[ -n $restore_options ]]
}
