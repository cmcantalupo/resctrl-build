#!/bin/bash
# SPDX-License-Identifier: GPL-2.0
# Usage: target.sh <command> [<arg>...]
# Test-host side of run-target.sh; needs passwordless sudo, UEFI and GRUB.
#   entry <kver>        GRUB menu path of the kernel's normal entry
#   pin-default <kver>  make that entry GRUB's saved default
#   install <dir>       install <dir>/debs/*.deb; list new packages in <dir>/installed
#   preflight <kver>    check that a reboot into an installed kernel can work
#   boot-once <kver>    boot that kernel on the next reboot only
#   after-boot <kver>   check the running kernel and the boot state
#   tests <dir>         smoke.sh and conformance.sh, default rdt= and rdt=perf
#   remove <pkg>...     purge packages
set -euo pipefail

die() {
	echo "target.sh: $*" >&2
	exit 1
}

entry() {
	# shellcheck disable=SC2016  # literal GRUB variable
	sudo awk -v k="$1" -v q="'" '
		function id(line,   m, s) {
			m = "$menuentry_id_option " q
			s = substr(line, index(line, m) + length(m))
			return substr(s, 1, index(s, q) - 1)
		}
		/^submenu / { sub_id = id($0) }
		/^[ \t]+menuentry / && index($0, q "gnulinux-" k "-advanced-") {
			print sub_id ">" id($0)
			exit
		}' /boot/grub/grub.cfg
}

# The "linux" or "initrd" line of the kernel's normal entry, without the keyword.
entry_line() {
	sudo awk -v k="$1" -v w="$2" -v q="'" '
		index($0, q "gnulinux-" k "-advanced-") { on = 1; next }
		on && $1 == w { $1 = ""; sub(/^ +/, ""); print; exit }' /boot/grub/grub.cfg
}

# Kernel module behind a sysfs device: the first driver up its parent chain.
dev_module() {
	local p

	p=$(readlink -f "$1")
	while [[ $p == /sys/devices/* ]]; do
		if [[ -L $p/driver/module ]]; then
			basename "$(readlink -f "$p/driver/module")"
			return
		fi
		p=${p%/*}
	done
	return 1
}

# "<kind> <module>" for what a boot needs: disk and filesystem of / and
# /boot (kind root: must be in the initrd unless built in), block filesystems
# and NLS tables of /etc/fstab (kind mount: loaded on demand), and the NIC of
# the default route (kind net: ssh after the reboot).
boot_modules() {
	local mnt src disk nic m fs opts o

	for mnt in / /boot; do
		src=$(findmnt -no SOURCE "$mnt")
		disk=$(lsblk -no PKNAME "$src" | head -1)
		echo "root $(findmnt -no FSTYPE "$mnt")"
		m=$(dev_module "/sys/class/block/${disk:-${src#/dev/}}") ||
			die "no driver found for the disk behind $mnt"
		echo "root $m"
	done
	while read -r fs opts; do
		grep -qx $'\t'"$fs" /proc/filesystems || continue
		echo "mount $fs"
		for o in ${opts//,/ }; do
			case $o in
			codepage=*) echo "mount nls_cp${o#codepage=}" ;;
			iocharset=*) echo "mount nls_${o#iocharset=}" ;;
			esac
		done
	done < <(awk '!/^[ \t]*#/ && NF >= 4 { print $3, $4 }' /etc/fstab)
	nic=$(ip route show default | awk '{ for (i = 1; i < NF; i++) if ($i == "dev") { print $(i + 1); exit } }')
	[[ -n $nic ]] || die "no default route"
	m=$(dev_module "/sys/class/net/$nic") || die "no driver found for $nic"
	echo "net $m"
}

# Prints builtin or module, or fails if the kernel lacks the module.
mod_kind() {
	local d=/usr/lib/modules/$1 m=$2 u=${2//-/_}

	if grep -qE "/($m|$u)\.ko$" "$d/modules.builtin" 2>/dev/null; then
		echo builtin
	elif find "$d" \( -name "$m.ko*" -o -name "$u.ko*" \) -print -quit | grep -q .; then
		echo module
	else
		return 1
	fi
}

# Past failures on this kind of host: /boot not the partition GRUB reads,
# stacked /boot mounts, a grubenv GRUB cannot write (one-shot entries never
# clear), firmware booting a different loader than the current one.
check_boot_path() {
	local src fs cur order path want have

	(( $(findmnt -n /boot | wc -l) == 1 )) || die "/boot is mounted more than once"
	read -r src fs < <(findmnt -no SOURCE,FSTYPE /boot)
	case $src in /dev/mapper/* | /dev/md*) die "/boot is on $src; GRUB cannot write grubenv there" ;; esac
	case $fs in ext2 | ext3 | ext4 | vfat) ;; *) die "/boot is $fs; GRUB may not write grubenv on it" ;; esac
	sudo test -s /boot/grub/grubenv || die "/boot/grub/grubenv is missing"
	cur=$(sudo efibootmgr | sed -n 's/^BootCurrent: //p')
	order=$(sudo efibootmgr | sed -n 's/^BootOrder: //p')
	[[ ${order%%,*} == "$cur" ]] ||
		die "firmware BootOrder starts with ${order%%,*}, but this boot came from $cur"
	! sudo efibootmgr | grep -c '^BootNext' >/dev/null || die "a firmware BootNext is set"
	# shellcheck disable=SC1003  # backslashes of an EFI path
	path=$(sudo efibootmgr | grep "^Boot$cur" | grep -oiE '\\EFI\\[^\\]+\\' | head -1 | tr '\\' /)
	want=$(sudo cat "/boot/efi${path}grub.cfg" 2>/dev/null |
		grep -oE '[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}' | head -1)
	have=$(findmnt -no UUID /boot)
	[[ -n $want && $want == "$have" ]] ||
		die "GRUB in /boot/efi$path looks for /boot UUID '$want', but /boot is '$have'"
}

home_kver() {
	local saved

	saved=$(sudo grub-editenv list | sed -n 's/^saved_entry=//p')
	# Without the submenu path GRUB silently boots the newest kernel instead.
	[[ $saved == *'>'* ]] || die "saved_entry '$saved' has no submenu path; run pin-default"
	saved=${saved#*>gnulinux-}
	echo "${saved%-advanced-*}"
}

preflight() {
	local k=$1 home f kind m sb needs cp cs mods=()

	check_boot_path
	sb=$(od -An -tu1 /sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c 2>/dev/null |
		awk '{ print $NF }')
	[[ ${sb:-0} == 0 ]] || die "Secure Boot is on; the test kernels and the module are not signed for it"
	home=$(home_kver)
	[[ -n $(entry "$home") ]] || die "the saved default $home has no GRUB entry"
	[[ -n $(entry "$k") ]] || die "no GRUB entry for $k"
	for f in $(entry_line "$k" linux | cut -d' ' -f1) $(entry_line "$k" initrd); do
		[[ $f == /boot/* ]] || f=/boot$f
		sudo test -s "$f" || die "$f is missing or empty"
	done
	# Same arguments as the known-good kernel: rdt=perf, console, ...
	[[ $(entry_line "$k" linux | cut -d' ' -f2-) == "$(entry_line "$home" linux | cut -d' ' -f2-)" ]] ||
		die "kernel arguments of $k differ from $home"
	# Without it no module loads on demand: Fedora's /usr/bin/modprobe left
	# /boot/efi (vfat) unmounted and the host in emergency mode.
	f=$(sed -n 's/^CONFIG_MODPROBE_PATH="\(.*\)"$/\1/p' "/boot/config-$k")
	[[ -z $f || -x $f ]] || die "$k loads modules with $f, which this host lacks"
	needs=$(boot_modules | sort -u)
	if grep -qx 'mount vfat' <<<"$needs"; then
		# vfat mounts without codepage=/iocharset= use the kernel's defaults.
		cp=$(sed -n 's/^CONFIG_FAT_DEFAULT_CODEPAGE=//p' "/boot/config-$k")
		cs=$(sed -n 's/^CONFIG_FAT_DEFAULT_IOCHARSET="\(.*\)"$/\1/p' "/boot/config-$k")
		needs+=$'\n'"mount nls_cp${cp:-437}"$'\n'"mount nls_${cs:-iso8859-1}"
	fi
	while read -r kind m; do
		f=$(mod_kind "$k" "$m") || die "$k has no $m driver ($kind)"
		if [[ $kind == root && $f == module ]]; then
			# grep -c reads to the end: -q would SIGPIPE lsinitrd under pipefail.
			sudo lsinitrd "/boot/initrd.img-$k" | grep -cE "/$m\.ko(\.[a-z]+)?$" >/dev/null ||
				die "/boot/initrd.img-$k lacks $m"
		fi
		mods+=("$m:$f")
	done < <(sort -u <<<"$needs")
	echo "preflight $k: ok (default $home; ${mods[*]})"
}

after_boot() {
	[[ $(uname -r) == "$1" ]] || die "running $(uname -r), expected $1"
	check_boot_path
	if sudo grub-editenv list | grep -q '^next_entry=.'; then
		sudo grub-editenv /boot/grub/grubenv unset next_entry
		echo "WARNING: GRUB left next_entry set; cleared it"
	fi
	grep -qw 'rdt=perf' /proc/cmdline || echo "WARNING: no rdt=perf on the kernel command line"
	echo "booted $1; failed units: $(systemctl --failed --no-legend --plain | awk '{ print $1 }' | paste -sd' ')"
}

pin_default() {
	local e cur

	e=$(entry "$1")
	[[ -n $e ]] || die "no GRUB entry for $1"
	cur=$(sudo grub-editenv list | sed -n 's/^saved_entry=//p')
	if [[ $cur != "$e" ]]; then
		sudo grub-set-default "$e"
		echo "GRUB saved default: '$cur' -> '$e'"
	fi
}

install_debs() {
	local d=$1 f p avail sim new=()

	avail=$(df --output=avail -k /boot | tail -1)
	(( avail > 200 * 1024 )) || die "/boot has only $((avail / 1024)) MB free"
	for f in "$d"/debs/*.deb; do
		p=$(dpkg-deb -f "$f" Package)
		dpkg-query -W -f '${Status}' "$p" 2>/dev/null | grep -q 'ok installed' || new+=("$p")
	done
	printf '%s\n' "${new[@]}" > "$d/installed"
	# The host may have no network: a missing dependency must fail here, and
	# nothing may be removed.
	sim=$(sudo apt-get install -s --no-install-recommends "$d"/debs/*.deb 2>&1) ||
		{ echo "$sim" | tail -15 >&2; die "apt cannot install the packages"; }
	! grep -E '^Remv ' <<<"$sim" || die "installing would remove the packages above"
	sudo DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
		-o DPkg::Lock::Timeout=600 "$d"/debs/*.deb
}

boot_once() {
	local e

	e=$(entry "$1")
	[[ -n $e ]] || die "no GRUB entry for $1"
	sudo grub-reboot "$e"
	sudo grub-editenv list | grep -qxF "next_entry=$e" || die "next_entry is not $e"
	echo "next boot: $e"
}

run_tests() {
	local d=$1 res=$1/results ko mode r rc=0
	local -a args

	# shellcheck source=/dev/null
	ko=/usr/lib/modules/$(uname -r)/extra/$(. "$d/buildinfo.env" && echo "$RESCTRL_MODNAME").ko
	[[ -f $ko ]] || die "$ko is missing"
	rm -rf "$res"
	mkdir -p "$res"
	{ uname -a; cat /proc/cmdline; } > "$res/uname.txt"
	# shellcheck disable=SC2024  # the user owns $res
	sudo dmesg > "$res/dmesg-boot.txt"
	for mode in default perf; do
		args=()
		[[ $mode == perf ]] && args=(rdt=perf)
		OUT=$res/smoke-$mode "$d/tests/smoke.sh" "$ko" "${args[@]}" \
			> "$res/smoke-$mode.log" 2>&1 && r=0 || r=$?
		if (( r )); then
			echo "smoke $mode: FAIL (exit $r)"
			rc=1
		else
			echo "smoke $mode: PASS"
		fi
		sudo dmesg | grep -F 'AET via' | tail -1 | sed "s/^/load $mode: /" || true
		REQUIRE_AET=1 OUT=$res/conformance-$mode "$d/tests/conformance.sh" "$ko" "$d/resctrl_tests" \
			"${args[@]}" > "$res/conformance-$mode.log" 2>&1 && r=0 || r=$?
		echo "conformance $mode: $(conformance_verdict "$res/conformance-$mode" "$r")"
		(( r == 0 )) || rc=1
	done
	return "$rc"
}

# Counts explain differences; they must never upgrade a failed runner to PASS.
conformance_verdict() {
	local o=$1 rc=$2 why same miss mism extra fails lost

	(( rc == 0 )) && { echo PASS; return; }
	why=$(sed -n 's/^== verdict: FAIL: //p' "$o.log" || true)
	same=$(grep -c '^selftests: same result for every test' "$o.log" || true)
	miss=$(grep -c '^MISSING: ' "$o.log" || true)
	mism=$(grep -c '^MISMATCH: ' "$o.log" || true)
	extra=$(grep -c '^EXTRA: ' "$o.log" || true)
	fails=$(grep -c '^FAIL: ' "$o/resctrl-build-features.txt" 2>/dev/null || true)
	# Compare check names only, as conformance.sh does; details differ between runs.
	lost=$(LC_ALL=C comm -23 <(grep '^PASS: ' "$o/resctrl-features.txt" 2>/dev/null | cut -d: -f1,2 | LC_ALL=C sort) \
		<(grep '^PASS: ' "$o/resctrl-build-features.txt" 2>/dev/null | cut -d: -f1,2 | LC_ALL=C sort) | wc -l)
	echo "FAIL (exit $rc): ${why:-no verdict}; selftests same=$same, missing $miss, mismatched $mism, extra $extra, module FAILs $fails, kernel PASSes lost $lost; see $o.log"
}

remove() {
	(( $# )) || return 0
	sudo DEBIAN_FRONTEND=noninteractive apt-get purge -y -o DPkg::Lock::Timeout=600 "$@"
}

cmd=${1:?command}
shift
case $cmd in
entry) entry "$@" ;;
pin-default) pin_default "$@" ;;
install) install_debs "$@" ;;
preflight) preflight "$@" ;;
boot-once) boot_once "$@" ;;
after-boot) after_boot "$@" ;;
tests) run_tests "$@" ;;
remove) remove "$@" ;;
*) die "unknown command $cmd" ;;
esac
