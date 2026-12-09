#!/bin/bash
# SPDX-License-Identifier: GPL-2.0
# Usage: access.sh --user <name> [--buildinfo <file>] [<module.ko> | <module-name>]
# Access and defaults test: V-01 to V-05 and V-16 of the SDL211 validation plan.
# Run on a reserved target as a user with passwordless sudo. <name> is an
# account without sudo rights. The module loads with no parameters (insmod of
# a .ko, else modprobe of the installed module, resctrl_compat by default),
# mounts with no options, and unloads afterwards. Prints PASS, FAIL or SKIP
# per case and exits 1 on any FAIL. --buildinfo is the installed package's
# BUILDINFO, found under /usr/share/doc when omitted.
set -euo pipefail
# The checks match English diagnostics, so no locale may translate them.
export LC_ALL=C

here=$(cd "$(dirname "$0")" && pwd)
# shellcheck source-path=SCRIPTDIR source=lib/resctrl-lifecycle.sh
source "$here/lib/resctrl-lifecycle.sh"

mnt=/run/resctrl-build
noise_re='WARNING:|BUG:|KASAN|Oops|general protection fault|Call Trace:|UBSAN|lockdep|possible circular|Kernel panic'
# x86-64 kernel pointers with either 4-level or 5-level paging.
addr_re='(^|[^0-9a-f])(0x)?ff[0-9a-f]{14}($|[^0-9a-f])'
passes=0
fails=0
skips=0
groups=()
scratch=()
pid=
run_mark=
mount_dir_owned=0
probe_group=
mon_group=

usage() {
	echo "Usage: $0 --user <name> [--buildinfo <file>] [<module.ko> | <module-name>]" >&2
	exit 2
}

pass() { passes=$((passes + 1)); echo "PASS: $1"; }
fail() { fails=$((fails + 1)); echo "FAIL: $1"; }
skip() { skips=$((skips + 1)); echo "SKIP: $1 ($2)"; }
die() { echo "FAIL: $*" >&2; exit 1; }

# The kernel log from a marker on; one marker per group of cases.
mark() {
	local m
	m=access-test-$$-$(date +%s%N)
	printf '%s\n' "$m" | sudo -n tee /dev/kmsg >/dev/null
	printf '%s\n' "$m"
}

# The kernel log from a marker on. Fails when the log can't be read or the ring buffer
# has overwritten the marker, so that an empty result is never mistaken for a clean log.
log_since() {
	local log
	log=$(sudo -n dmesg) || return 1
	[[ $log == *"$1"* ]] || return 1
	sed -n "/$1/,\$p" <<<"$log"
}

quiet() {
	local log out
	if ! log=$(log_since "$1"); then
		skip "$2: kernel log" "unreadable, or the marker was overwritten"
		return 0
	fi
	out=$(grep -E "$noise_re" <<<"$log" | head -n 5 || true)
	if [[ -z $out ]]; then
		pass "$2: no warning, oops or sanitizer report in the kernel log"
	else
		fail "$2: the kernel log reports: ${out//$'\n'/ | }"
	fi
}

# probe <who> <offset> <payload> <file>...: one write(2) per file, after an
# lseek to <offset> if nonzero. <payload> takes backslash escapes. Prints
# "<errno> <file>", errno 0 meaning written, or "seek <file>".
probe() {
	local who=$1 offset=$2 payload=$3
	shift 3
	sudo -n -u "$who" python3 -c 'import os, sys
off = int(sys.argv[1])
data = sys.argv[2].encode("latin-1").decode("unicode_escape").encode("latin-1")
for path in sys.argv[3:]:
    try:
        fd = os.open(path, os.O_WRONLY)
    except OSError as e:
        print(e.errno, path)
        continue
    try:
        if off:
            try:
                os.lseek(fd, off, os.SEEK_SET)
            except OSError:
                print("seek", path)
                continue
        try:
            os.write(fd, data)
            print(0, path)
        except OSError as e:
            print(e.errno, path)
    finally:
        os.close(fd)' "$offset" "$payload" "$@" </dev/null
}

# denied <case> <command>...: the user runs it, and it fails with a permission error.
denied() {
	local what=$1 out
	shift
	if out=$(sudo -n -u "$user" env LC_ALL=C "$@" 2>&1); then
		fail "$what: succeeded: $out"
		return 0
	fi
	out=${out,,}
	if [[ $out == *"permission denied"* || $out == *"not permitted"* || $out == *"must be superuser"* || $out == *"must be root"* ]]; then
		pass "$what"
	else
		fail "$what: failed, but not with a permission error: ${out//$'\n'/ | }"
	fi
}

# The files the user can read under <dir>, relative and sorted.
readable_files() {
	sudo -n -u "$user" find "$1" -type f -readable -printf '%P\n' | LC_ALL=C sort
}

# Read every readable file under <dir> as the user and look for kernel addresses.
scan_addresses() {
	local content errs out rc=0
	errs=$(mktemp)
	content=$(sudo -n -u "$user" find "$1" -type f -readable -exec cat {} + 2>"$errs") || rc=$?
	if (( rc )); then
		fail "$2: could not read every file, so the scan proves nothing: $(head -n 3 "$errs" | tr '\n' ' ')"
		rm -f "$errs"
		return 0
	fi
	rm -f "$errs"
	# grep exits 1 for no match and 2 for an error.
	if out=$(grep -iE "$addr_re" <<<"$content"); then
		fail "$2: kernel address: $(head -n 3 <<<"$out" | tr '\n' ' ')"
	elif (( $? == 1 )); then
		pass "$2: no kernel address in any file the user can read"
	else
		fail "$2: grep failed"
	fi
}

find_buildinfo() {
	local f
	for f in /usr/share/doc/*/BUILDINFO /usr/share/doc/*/*/BUILDINFO; do
		[[ -f $f ]] || continue
		if grep -qxF "RESCTRL_MODNAME=$RESCTRL_MODNAME" "$f" && grep -qxF "KVER=$(uname -r)" "$f"; then
			echo "$f"
			return
		fi
	done
}

trace_events_dir() {
	local d
	for d in /sys/kernel/tracing /sys/kernel/debug/tracing; do
		if sudo -n test -d "$d/events/$RESCTRL_MODNAME"; then
			echo "$d/events/$RESCTRL_MODNAME"
			return
		fi
	done
}

remove_groups() {
	local i rc=0
	for (( i = ${#groups[@]} - 1; i >= 0; i-- )); do
		sudo -n rmdir "${groups[i]}" || rc=1
	done
	groups=()
	return "$rc"
}

# shellcheck disable=SC2317  # invoked by the EXIT trap
cleanup() {
	local rc=$? cleanup_rc=0 d i
	trap - EXIT
	set +e
	if [[ -n $pid ]]; then
		sudo -n -u "$user" kill "$pid" 2>/dev/null
	fi
	remove_groups || cleanup_rc=1
	for (( i = ${#scratch[@]} - 1; i >= 0; i-- )); do
		d=${scratch[i]}
		if mountpoint -q "$d"; then
			sudo -n umount "$d" || cleanup_rc=1
		fi
		sudo -n rmdir "$d" || cleanup_rc=1
	done
	cleanup_test_host keep || cleanup_rc=1
	if (( mount_dir_owned && !mount_owned )); then
		sudo -n rmdir "$mnt" || cleanup_rc=1
	fi
	if [[ -n $run_mark ]] && (( !cleanup_rc )); then
		quiet "$run_mark" "whole run, including unload"
	fi
	if (( !cleanup_rc )); then
		release_test_host || cleanup_rc=1
	fi
	if (( cleanup_rc )); then
		echo "FAIL: cleanup incomplete; reservation retained at $test_lock" >&2
		rc=1
	fi
	echo "access: $passes passed, $fails failed, $skips skipped"
	(( fails )) && rc=1
	exit "$rc"
}

user=
buildinfo=
target=
while (( $# )); do
	case $1 in
	--user) (( $# >= 2 )) || usage; user=$2; shift 2 ;;
	--buildinfo) (( $# >= 2 )) || usage; buildinfo=$2; shift 2 ;;
	-*) usage ;;
	*) [[ -z $target ]] || usage; target=$1; shift ;;
	esac
done
[[ -n $user ]] || usage

uid=$(id -u -- "$user") || die "no such user: $user"
(( uid != 0 )) || die "$user is root; the test needs an unprivileged account"
sudo -n true || die 'passwordless sudo is required'
# A user with sudo rules, even password-protected ones, is not unprivileged.
sudo_rules=$(LC_ALL=C sudo -n -l -U "$user" 2>&1) || true
if [[ $sudo_rules == *"may run the following commands"* ]]; then
	die "user $user has sudo privileges; refusing to run"
elif [[ $sudo_rules != *"is not allowed to run sudo"* ]]; then
	die "cannot verify the sudo policy for $user: $sudo_rules"
fi
if [[ -n $buildinfo ]]; then
	buildinfo=$(realpath -e -- "$buildinfo") || die "no such file: $buildinfo"
fi
if [[ -f $target ]]; then
	target=$(realpath -e -- "$target")
fi
# Commands run as the user must not start in a directory it can't enter.
cd /

ko=
if [[ -f $target ]]; then
	ko=$(realpath -e -- "$target")
	RESCTRL_MODNAME=$(modinfo -F name "$ko") || die "cannot read $ko"
else
	RESCTRL_MODNAME=${target:-resctrl_compat}
	ko=$(modinfo -n "$RESCTRL_MODNAME" 2>/dev/null) || die "module $RESCTRL_MODNAME is not installed for $(uname -r)"
	RESCTRL_MODNAME=$(modinfo -F name "$ko") || die "cannot read $ko"
fi
[[ -n $RESCTRL_MODNAME ]] || die 'no module name'

trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
reserve_test_host || die 'host reservation/preflight failed'
mountpoint -q "$mnt" && die "$mnt is already mounted; refusing to touch it"
save_builtin_mount || die 'unsafe baseline mount'
run_mark=$(mark)

# What the kernel's own resctrl shows the user, for the V-04 comparison.
builtin_files=
builtin_aet=
if [[ -n $restore_options ]]; then
	builtin_files=$(readable_files /sys/fs/resctrl)
	builtin_aet=$(sudo -n find /sys/fs/resctrl -name '*PERF_PKG*' -print -quit)
	sudo -n umount /sys/fs/resctrl
	remount=1
fi

if [[ -f $target ]]; then
	sudo -n insmod "$ko"
else
	sudo -n modprobe "$RESCTRL_MODNAME"
fi
module_owned=1
if [[ ! -e $mnt ]]; then
	sudo -n mkdir "$mnt"
	mount_dir_owned=1
fi
sudo -n mount -t resctrl resctrl "$mnt"
mount_owned=1
[[ $(lsmod | awk -v name="$RESCTRL_MODNAME" '$1 == name { print $3 }') == 1 ]] ||
	die "mount -t resctrl did not mount $RESCTRL_MODNAME"
echo "Running the access tests as $user against $RESCTRL_MODNAME ($ko)"

# V-16: production defaults, with the default mount.
m=$(mark)
rdt=$(cat "/sys/module/$RESCTRL_MODNAME/parameters/rdt" 2>&1) || true
if [[ -z $rdt || $rdt == '(null)' ]]; then
	pass "V-16 the rdt parameter is empty"
else
	fail "V-16 the rdt parameter is '$rdt'"
fi
options=$(findmnt -rn -o OPTIONS --mountpoint "$mnt")
if [[ ,$options, =~ ,(debug|cdp|cdpl2|mba_MBps), ]]; then
	fail "V-16 mount with no options shows $options"
else
	pass "V-16 mount with no options: $options"
fi
if sudo -n mountpoint -q /sys/kernel/debug; then
	if sudo -n test -d "/sys/kernel/debug/$RESCTRL_MODNAME"; then
		listing=$(sudo -n find "/sys/kernel/debug/$RESCTRL_MODNAME" -mindepth 1)
		if [[ -z $listing ]]; then
			pass "V-16 the $RESCTRL_MODNAME debugfs directory is empty"
		else
			fail "V-16 the debugfs directory holds: ${listing//$'\n'/ }"
		fi
	else
		fail "V-16 no $RESCTRL_MODNAME debugfs directory, which docs/security.md documents as empty"
	fi
else
	skip "V-16 debugfs directory" "debugfs is not mounted"
fi
events=$(trace_events_dir)
if [[ -n $events ]]; then
	state=$(sudo -n cat "$events/enable")
	if [[ $state == 0 ]]; then
		pass "V-16 the trace events are off"
	else
		fail "V-16 trace events enable is '$state'"
	fi
else
	skip "V-16 trace events" "no events/$RESCTRL_MODNAME in tracefs"
fi
[[ -n $buildinfo ]] || buildinfo=$(find_buildinfo)
if [[ -z $buildinfo ]]; then
	skip "V-16 build record" "no BUILDINFO of an installed package for $(uname -r); pass --buildinfo"
else
	# KERNFS_REV is not recorded; the record shows an explicit one as KERNFS_SOURCE "git <rev>".
	source_line=$(sed -n 's/^KERNFS_SOURCE=//p' "$buildinfo")
	if grep -qx 'FORCE_TASK_MAP=0' "$buildinfo" && grep -qx 'FORCE_PMT_DVSEC=0' "$buildinfo" &&
		[[ -n $source_line && $source_line != git* ]]; then
		pass "V-16 the build record has FORCE_*=0 and no KERNFS_REV ($buildinfo)"
	else
		fail "V-16 the build record has FORCE_* set or an explicit KERNFS_REV: $(grep -E '^(FORCE_|KERNFS_SOURCE)' "$buildinfo" | tr '\n' ' ')"
	fi
fi
quiet "$m" V-16

# V-04, default mount, before any group exists.
m=$(mark)
scan_addresses "$mnt" "V-04 default mount"
if [[ -z $restore_options ]]; then
	skip "V-04 compared with the kernel's resctrl" "the kernel's resctrl was not mounted"
elif [[ ,$restore_options, =~ ,(cdp|cdpl2), ]]; then
	skip "V-04 compared with the kernel's resctrl" "the kernel's resctrl was mounted with $restore_options"
else
	extra=$(LC_ALL=C comm -13 <(printf '%s\n' "$builtin_files") <(readable_files "$mnt"))
	# AET files are additions only when the kernel's resctrl has none, even for root.
	if [[ -z $builtin_aet ]]; then
		extra=$(grep -v PERF_PKG <<<"$extra" || true)
	fi
	if [[ -z $extra ]]; then
		pass "V-04 the module shows the user no file the kernel's resctrl lacks"
	else
		fail "V-04 files the kernel's resctrl lacks: ${extra//$'\n'/ }"
	fi
fi
quiet "$m" V-04

# Scratch groups: a control group, and a monitor group in it where supported.
probe_group=$mnt/access-$$
sudo -n mkdir "$probe_group"
groups+=("$probe_group")
if [[ -d $probe_group/mon_groups ]]; then
	mon_group=$probe_group/mon_groups/access-mon
	sudo -n mkdir "$mon_group"
	groups+=("$mon_group")
fi

# V-01: the user's write of 0 is denied on every writable file.
m=$(mark)
mapfile -t controls < <(sudo -n find "$mnt" -type f -perm /222)
if (( ${#controls[@]} == 0 )); then
	fail "V-01 no writable file under $mnt"
else
	bad=$(probe "$user" 0 0 "${controls[@]}" | awk '$1 != 1 && $1 != 13')
	if [[ -z $bad ]]; then
		pass "V-01 the write of 0 is denied on all ${#controls[@]} writable files"
	else
		fail "V-01 not denied (errno file): ${bad//$'\n'/; }"
	fi
fi
quiet "$m" V-01

# V-02: only a privileged user loads, mounts or configures.
m=$(mark)
denied "V-02 mkdir of a control group" mkdir "$mnt/access-user"
if [[ -d $mnt/mon_groups ]]; then
	denied "V-02 mkdir of a monitor group" mkdir "$mnt/mon_groups/access-user"
fi
# Targets outside resctrl, so that only the permission check can refuse.
sub=$(sudo -n mktemp -d /tmp/access-mount.XXXXXX)
scratch+=("$sub")
sudo -n chmod 755 "$sub"
denied "V-02 mount in the initial namespace" mount -t resctrl resctrl "$sub"
if sudo -n -u "$user" unshare -Urm true 2>/dev/null; then
	denied "V-02 mount in a user namespace" unshare -Urm mount -t resctrl resctrl "$sub"
else
	skip "V-02 mount in a user namespace" "unprivileged user namespaces are not available"
fi
if sudo -n -u "$user" test -r "$ko"; then
	denied "V-02 insmod" insmod "$ko"
else
	skip "V-02 insmod" "$user cannot read $ko, so insmod would fail before the kernel's check"
fi
# The mounted module is in use. rmmod --force bypasses the userspace use-count
# check and reaches the kernel permission check, regardless of how it was loaded.
denied "V-02 rmmod --force" rmmod --force "$RESCTRL_MODNAME"
r=$(probe "$user" 0 x "/sys/module/$RESCTRL_MODNAME/parameters/rdt")
if [[ $r == "1 "* || $r == "13 "* ]]; then
	pass "V-02 writing the rdt parameter is denied"
else
	fail "V-02 writing the rdt parameter: $r"
fi
if sudo -n mountpoint -q /sys/kernel/debug; then
	denied "V-02 listing debugfs" ls /sys/kernel/debug
else
	skip "V-02 listing debugfs" "debugfs is not mounted"
fi
if [[ -n $events ]]; then
	if sudo -n -u "$user" ls "$events" >/dev/null 2>&1; then
		skip "V-02 listing the trace events" "tracefs is world-listable; the enable write is checked next"
	else
		denied "V-02 listing the trace events" ls "$events"
	fi
	r=$(probe "$user" 0 1 "$events/enable")
	if [[ $r == "1 "* || $r == "13 "* ]]; then
		pass "V-02 enabling the trace events is denied"
	else
		fail "V-02 enabling the trace events: $r"
	fi
else
	skip "V-02 trace events" "no events/$RESCTRL_MODNAME in tracefs"
fi
quiet "$m" V-02

# V-03: a delegated owner of tasks moves only their own tasks.
m=$(mark)
deleg=$mnt/access-deleg-$$
sudo -n mkdir "$deleg"
groups+=("$deleg")
# nohup: under sudo's pty, closing it would hang up the child.
pid=$(sudo -n -u "$user" bash -c 'nohup sleep 300 </dev/null >/dev/null 2>&1 & echo $!')
sudo -n chown "$user" "$deleg/tasks"
r=$(probe "$user" 0 "$pid\\n" "$deleg/tasks")
if [[ $r == "0 $deleg/tasks" ]] && grep -qx "$pid" "$deleg/tasks"; then
	pass "V-03 the delegated owner moves their own task"
	r=$(probe "$user" 0 '1\n' "$deleg/tasks")
	errno=${r%% *}
	status=$(cat "$mnt/info/last_cmd_status")
	if [[ $errno != 1 && $errno != 13 ]]; then
		fail "V-03 the write of root's PID 1 gave '$r'"
	elif [[ $status != *"No permission to move task"* ]]; then
		fail "V-03 last_cmd_status says '$status', not why the move failed"
	elif ! grep -qx 1 "$mnt/tasks"; then
		fail "V-03 PID 1 left the default group"
	else
		pass "V-03 root's task stays: errno $errno, last_cmd_status '$status'"
	fi
else
	fail "V-03 the delegation did not work, so the test proves nothing: $r"
fi
sudo -n -u "$user" kill "$pid" || true
pid=
quiet "$m" V-03

# V-05: writes are validated, by root and by the user.
m=$(mark)
reset_status() {
	local r
	r=$(probe root 0 'shareable\n' "$probe_group/mode")
	[[ $r == "0 $probe_group/mode" ]] || die "cannot reset last_cmd_status: $r"
	[[ $(cat "$mnt/info/last_cmd_status") == ok ]] || die 'last_cmd_status is not ok after a successful write'
}

# <file>: "name|offset|payload|kind" lines; kind fail means the write must fail.
v05_cases() {
	local bad big
	case ${1##*/} in
	schemata) bad='nosuchresource:0=1\n' ;;
	tasks) bad='notapid\n' ;;
	cpus) bad='zz\n' ;;
	cpus_list) bad='notacpu\n' ;;
	mode) bad='nosuchmode\n' ;;
	esac
	big=$(head -c 5000 /dev/zero | tr '\0' x)
	printf '%s|%s|%s|%s\n' \
		'empty write' 0 '' any \
		'write longer than a page' 0 "$big" fail \
		'NUL write' 0 '\0\n' any \
		'invalid value' 0 "$bad" fail \
		'invalid value at an odd offset' 3 "$bad" fail
}

v05_files=("$probe_group"/{schemata,tasks,cpus,cpus_list,mode})
if [[ -n $mon_group ]]; then
	v05_files+=("$mon_group"/{tasks,cpus,cpus_list})
fi
user_bad=
user_probes=0
# V-03 left its own status behind.
reset_status
for f in "${v05_files[@]}"; do
	[[ -f $f ]] || continue
	label=${f#"$mnt"/}
	while IFS='|' read -r name offset payload kind; do
		r=$(probe root "$offset" "$payload" "$f")
		errno=${r%% *}
		# Only a write that ends in a newline gets as far as the parser's status.
		if [[ $errno == seek ]]; then
			skip "V-05 root, $label, $name" "the file does not seek"
		elif [[ $kind == fail && $errno == 0 ]]; then
			fail "V-05 root, $label, $name: the write succeeded"
		else
			status=$(cat "$mnt/info/last_cmd_status")
			if [[ $errno != 0 && $payload == *'\n' && ( -z $status || $status == ok* ) ]]; then
				fail "V-05 root, $label, $name: errno $errno, but last_cmd_status says '$status'"
			else
				pass "V-05 root, $label, $name: errno $errno"
			fi
		fi
		reset_status
		r=$(probe "$user" "$offset" "$payload" "$f")
		user_probes=$((user_probes + 1))
		if [[ $r != "1 "* && $r != "13 "* ]]; then
			user_bad+="$label/$name: $r; "
		fi
	done < <(v05_cases "$f")
done
if [[ -z $user_bad ]]; then
	pass "V-05 the user's writes are all denied ($user_probes probes)"
else
	fail "V-05 the user's writes were not denied: $user_bad"
fi

# The option parser needs root: a privileged mount must reject the option.
sub=$(sudo -n mktemp -d /tmp/access-bogus.XXXXXX)
scratch+=("$sub")
sudo -n chmod 755 "$sub"
if out=$(sudo -n env LC_ALL=C mount -t resctrl -o bogus resctrl "$sub" 2>&1); then
	sudo -n umount "$sub"
	fail "V-05 resctrl mounted with -o bogus"
else
	out=${out,,}
	if [[ $out == *invalid* || $out == *"bad option"* || $out == *unknown* ]]; then
		pass "V-05 mount -o bogus is rejected: ${out//$'\n'/ }"
	else
		fail "V-05 mount -o bogus failed for another reason: ${out//$'\n'/ }"
	fi
fi
denied "V-05 mount -o bogus by the user" mount -t resctrl -o bogus resctrl "$sub"
quiet "$m" V-05

# V-04 with the debug option; it needs a remount, so no group may exist.
m=$(mark)
remove_groups || die 'cannot remove the scratch groups'
unmount_test || die 'unmount failed'
sudo -n mount -t resctrl -o debug resctrl "$mnt"
mount_owned=1
scan_addresses "$mnt" "V-04 mount -o debug"
quiet "$m" "V-04 -o debug"

# V-04: the module's own kernel log lines.
if ! log=$(log_since "$run_mark"); then
	skip "V-04 the module's kernel log lines" "the log is unreadable, or the marker was overwritten"
else
	lines=$(grep -F "$RESCTRL_MODNAME" <<<"$log" | grep -iE "$addr_re" | head -n 3 || true)
	if [[ -z $lines ]]; then
		pass "V-04 no kernel address in the module's kernel log lines"
	else
		fail "V-04 kernel address in the log: ${lines//$'\n'/ | }"
	fi
fi
