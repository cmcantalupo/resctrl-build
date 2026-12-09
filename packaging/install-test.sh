#!/bin/bash
# SPDX-License-Identifier: GPL-2.0
# Usage: install-test.sh <dnf|tdnf|zypper|apt>
# Run by the install-test target of docker/<label>/Dockerfile as root in a
# fresh container of the row's image, with the row directory at /w. Installs
# the row's kernel packages from /w/pkgs without running their scripts (no
# initramfs in a container), then the binary package from /w/packages with
# its scripts.
# Checks that the module matches the kernel, resolves against the kernel's
# exported symbols and is found by modprobe; removes the package and checks
# that the module is gone. Nothing is loaded. Also checks that the package
# documents its build (BUILDINFO), that every packaged file is root-owned
# with mode 0644 (directories 0755, V-22), and that the module has no trace of
# pseudo-locking, `cpu_resctrl_groups` or `proc_resctrl_show` (V-20). The live access
# tests are tests/access.sh, run on a reserved host.
set -euo pipefail

family=$1
# shellcheck source=/dev/null
. /w/buildinfo.env
: "${KVER:?}" "${MODDIR:?}" "${RESCTRL_MODNAME:?}"

die() {
	echo "install-test.sh: FAIL: $*" >&2
	exit 1
}

case $family in
dnf) dnf -y install kmod binutils ;;
tdnf) tdnf -y install kmod binutils gawk ;;
zypper) zypper -n install kmod binutils ;;
apt)
	export DEBIAN_FRONTEND=noninteractive
	# apt-get update only warns when a download fails, then works from stale lists.
	printf 'Acquire::Retries "5";\nAPT::Update::Error-Mode "any";\n' > /etc/apt/apt.conf.d/80resctrl-build
	apt-get update
	# linux-base: the kernel's pre-dependency, which its preinst runs.
	apt-get install -y --no-install-recommends kmod linux-base binutils
	;;
*) die "unknown package family $family" ;;
esac

shopt -s nullglob
if [[ $family == apt ]]; then
	packages=(/w/packages/*.deb)
	(( ${#packages[@]} == 1 )) || die "expected one binary package, found ${#packages[@]}"
	package=${packages[0]}
	name=$(dpkg-deb -f "$package" Package)
	contents=$(dpkg-deb -c "$package" | sed -n 's|^-.* \./|/|p')
	entries=$(dpkg-deb -c "$package" | awk '{ split($2, o, "/"); print $1, o[1], o[2], $6 }')
	dpkg --unpack --force-depends /w/pkgs/*.deb
	# Only record the kernel as installed; its scripts would build an initramfs.
	sed -i '/^Package: \(linux-\)/,/^$/ s/^Status: install ok unpacked$/Status: install ok installed/' \
		/var/lib/dpkg/status
	dpkg -i "$package"
	remove=(dpkg --purge "$name")
else
	packages=()
	for f in /w/packages/*.rpm; do
		[[ $f == *.src.rpm ]] || packages+=("$f")
	done
	(( ${#packages[@]} == 1 )) || die "expected one binary package, found ${#packages[@]}"
	package=${packages[0]}
	contents=$(rpm -qp --qf '[%{FILEMODES:perms} %{FILENAMES}\n]' "$package" | sed -n 's/^-[^ ]* //p')
	entries=$(rpm -qp --qf '[%{FILEMODES:perms} %{FILEUSERNAME} %{FILEGROUPNAME} %{FILENAMES}\n]' "$package")
	rpm -i --noscripts --nodeps --excludedocs /w/pkgs/*.rpm
	# Our package is unsigned; RPM 6 (Fedora 45) refuses it by default.
	rpm -i --nosignature "$package"
	remove=(rpm -e "$(rpm -qp --qf '%{NAME}-%{VERSION}-%{RELEASE}' "$package")")
fi
# Container images may skip docs on install; check the package's file list.
[[ $contents =~ /share/doc/[^[:space:]]+/BUILDINFO($|[[:space:]]) ]] || die "no BUILDINFO in $package"
# Packages for other kernels install side by side only if every file names this one.
kname=$(tr '[:upper:]' '[:lower:]' <<<"$KVER" | sed 's/[^a-z0-9.+-]/-/g')
shared=$(grep -vF -e "$KVER" -e "$kname" <<<"$contents" || true)
[[ -z $shared ]] || die "files that packages for other kernels would also own: $shared"
# V-22: entries are "perms owner group path". Symlinks have no mode of their own.
[[ -n $entries ]] || die "no entries in $package"
loose=$(awk '$2 != "root" || $3 != "root" { print; next }
	$1 ~ /^l/ { next }
	$1 == "-rw-r--r--" || $1 == "drwxr-xr-x" { next }
	{ print }' <<<"$entries")
[[ -z $loose ]] || die "entries that are not root-owned 0644 files or 0755 directories: $loose"

module=
for f in "$MODDIR/$KVER"/{extra,updates}/"$RESCTRL_MODNAME.ko"; do
	[[ -f $f ]] && module=$f
done
[[ -n $module ]] || die "no $RESCTRL_MODNAME.ko under $MODDIR/$KVER"
# -d: the sections the kernel loads. A module built with debug info also names the
# unused stubs of pseudo-locking in .debug_str.
legacy_data=$(strings -d "$module") || die "cannot scan loaded sections of $module"
legacy_symbols=$(nm --defined-only "$module") || die "cannot read defined symbols of $module"
legacy=$(
	{
		printf '%s\n' "$legacy_data"
		printf '%s\n' "$legacy_symbols"
	} | grep -E 'pseudo_lock|cpu_resctrl_groups|proc_resctrl_show' || true
)
[[ -z $legacy ]] || die "$module has legacy or debug strings: $legacy"
vermagic=$(modinfo -F vermagic "$module")
[[ ${vermagic%% *} == "$KVER" ]] || die "vermagic '$vermagic' is not for $KVER"
modprobe -S "$KVER" --show-depends "$RESCTRL_MODNAME" | grep -F "/$RESCTRL_MODNAME.ko" ||
	die "modprobe does not find $RESCTRL_MODNAME"
map=
# Debian ships a placeholder System.map without the export table.
for f in "$MODDIR/$KVER/System.map" "/boot/System.map-$KVER"; do
	[[ -f $f ]] && grep -q ' __ksymtab_' "$f" && { map=$f; break; }
done
if [[ -n $map ]]; then
	unresolved=$(depmod -n -e -F "$map" "$KVER" 2>&1 >/dev/null | grep -F "$RESCTRL_MODNAME.ko" || true)
	[[ -z $unresolved ]] || die "unresolved symbols: $unresolved"
	echo "symbols resolve against $map"
else
	echo "no System.map with exported symbols for $KVER: symbol check skipped"
fi

"${remove[@]}"
[[ ! -e $module ]] || die "$module remains after removal"
if modprobe -S "$KVER" --show-depends "$RESCTRL_MODNAME" >/dev/null 2>&1; then
	die "modprobe still finds $RESCTRL_MODNAME after removal"
fi
echo "PASS: $(basename "$package") installs, matches $KVER and removes cleanly"
