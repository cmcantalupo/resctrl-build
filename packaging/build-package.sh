#!/bin/bash
# SPDX-License-Identifier: GPL-2.0
# Usage: build-package.sh <dnf|tdnf|zypper|apt>
# Run by docker/<label>/Dockerfile as root in a row's container, after the
# source sync for the row's kernel.
# Writes to /w/packages the source tarball (make dist), the binary package for
# that kernel and its source package: .rpm and .src.rpm, or .deb, .dsc and the
# Debian source tarballs, and the module to /w/out. The environment names the
# kernel (KVER, KDIR and MODDIR, the modules directory of its package), the
# module (RESCTRL_MODNAME) and the package (PKG_VERSION, MAINTAINER,
# RESCTRL_BUILD_COMMIT, SOURCE_DATE_EPOCH).
set -euo pipefail

family=$1
: "${LABEL:?}" "${KVER:?}" "${KDIR:?}" "${MODDIR:?}" "${RESCTRL_MODNAME:?}" "${PKG_VERSION:?}" "${MAINTAINER:?}"
w=/w
src=$w/src
here=$src/packaging
out=$w/packages
build=$w/pkgbuild
jobs=${BUILD_JOBS:-$(nproc)}
commit=${RESCTRL_BUILD_COMMIT:-unknown}
export SOURCE_DATE_EPOCH=${SOURCE_DATE_EPOCH:-$(date +%s)}
rm -rf "$out" "$build"
mkdir -p "$out" "$build" "$w/out"

die() {
	echo "build-package.sh: $*" >&2
	exit 1
}

# render <template> <output> NAME=value...: replaces every @NAME@.
render() {
	python3 - "$@" <<-'PY'
	import re, sys
	template, output, *pairs = sys.argv[1:]
	values = dict(pair.split("=", 1) for pair in pairs)
	with open(template) as source, open(output, "w") as target:
	    target.write(re.sub(r"@([A-Z_]+)@", lambda match: values[match.group(1)], source.read()))
	PY
}

# Prints the downloaded kernel package that installs modules.builtin of KVER.
kernel_package() {
	local f want=/modules/$KVER/modules.builtin

	for f in "$w"/pkgs/*; do
		case $f in
		*.rpm) rpm -qlp "$f" ;;
		*.deb) dpkg-deb -c "$f" | awk '{ print $NF }' ;;
		esac | awk -v want="$want" 'substr($0, length($0) - length(want) + 1) == want { found = 1 }
			END { exit !found }' && { echo "$f"; return; }
	done
	die "no downloaded kernel package installs $want"
}

# kmod: modinfo for the rpm and debhelper dependency generators of .ko files.
# The Dockerfiles install these as root, before the unprivileged build: install
# them here only when one is missing.
case $family in
dnf | tdnf | zypper) tools=(rpmbuild modinfo) ;;
apt) tools=(dpkg-buildpackage dh modinfo) ;;
*) die "unknown package family $family" ;;
esac
for tool in "${tools[@]}"; do
	command -v "$tool" > /dev/null && continue
	case $family in
	dnf) dnf -y install rpm-build kmod ;;
	tdnf) tdnf -y install rpm-build kmod ;;
	zypper) zypper -n install rpm-build kmod ;;
	apt) apt-get install -y --no-install-recommends dpkg-dev debhelper kmod ;;
	esac
	break
done

# Exact kernel dependencies: the module is only known good for this build.
kpkg=$(kernel_package)
if [[ $family == apt ]]; then
	kernel_dep=$(dpkg-deb -f "$kpkg" Package)
	build_dep=$(dpkg -S "$KDIR/.config" | cut -d: -f1 | cut -d, -f1)
else
	# rpm parses a release with two dashes (SUSE's -<flavor>) as a broken EVR.
	if [[ $KVER != *-*-* ]] &&
		rpm -qp --provides "$kpkg" | grep -Fx "kernel-uname-r = $KVER" >/dev/null; then
		kernel_dep="kernel-uname-r = $KVER"
	else
		kernel_dep=$(rpm -qp --qf '%{NAME} = %{VERSION}-%{RELEASE}' "$kpkg")
	fi
	devel=$(rpm -qf --qf '%{NAME}\n' "$KDIR/.config" | head -1)
	if [[ $KVER != *-*-* ]] &&
		rpm -q --provides "$devel" | grep -Fx "kernel-devel-uname-r = $KVER" >/dev/null; then
		build_dep="kernel-devel-uname-r = $KVER"
	else
		build_dep=$(rpm -q --qf '%{NAME} = %{VERSION}-%{RELEASE}\n' "$devel" | head -1)
	fi
fi
[[ -n $kernel_dep && -n $build_dep ]] || die "cannot name the kernel packages of $KVER"

# make dist lists the files with git; the copied tree has no repository.
git -C "$src" rev-parse --git-dir >/dev/null 2>&1 || git init -q "$src"
make -s -C "$src" dist AUTO_SYNC=0 KDIR="$KDIR" RESCTRL_BUILD_VERSION="$PKG_VERSION" DIST_DIR="$build" >/dev/null
tarball=$build/resctrl-build-$PKG_VERSION.tar.gz
# One tarball per row: its kernfs matches only this kernel.
source_tarball=resctrl-build-$PKG_VERSION-$LABEL.tar.gz
cp "$tarball" "$out/$source_tarball"

# Debian package names allow only [a-z0-9.+-]; rpm names also allow _.
kname=$(tr '[:upper:]' '[:lower:]' <<<"$KVER" | sed 's/[^a-z0-9.+-]/-/g')
[[ $KVER =~ ^[A-Za-z0-9._+-]+$ ]] || die "unexpected kernel release $KVER"
values=(VERSION="$PKG_VERSION" KVER="$KVER" KDIR="$KDIR" MODDIR="$MODDIR" MODNAME="$RESCTRL_MODNAME"
	COMMIT="${commit:0:12}" MAINTAINER="$MAINTAINER" KERNEL_REQUIRES="$kernel_dep")

rpm_package() {
	local top=$build/rpm name spec_in
	local extra=()

	if [[ $family == zypper ]]; then
		local flavor=${KVER##*-} base=${KVER%-*}
		[[ $flavor =~ ^[a-z][a-z0-9_]*$ ]] || die "no kernel flavor in $KVER"
		name=resctrl-kmp-$flavor
		spec_in=$here/suse/resctrl-kmp.spec.in
		extra=(KVER_RPM="${base//-/_}")
	else
		name=kmod-resctrl-$KVER
		spec_in=$here/rpm/kmod-resctrl.spec.in
	fi
	mkdir -p "$top/SOURCES" "$top/SPECS"
	cp "$tarball" "$top/SOURCES/$source_tarball"
	cp "$w/buildinfo.env" "$top/SOURCES/BUILDINFO"
	render "$spec_in" "$top/SPECS/$name.spec" "${values[@]}" "${extra[@]}" NAME="$name" \
		SOURCE="$source_tarball" KERNEL_BUILDREQUIRES="$build_dep" \
		CHANGELOG_DATE="$(LC_ALL=C date -u -d "@$SOURCE_DATE_EPOCH" '+%a %b %d %Y')"
	rpmbuild -ba --define "_topdir $top" --define "_smp_mflags -j$jobs" "$top/SPECS/$name.spec"
	cp "$top"/RPMS/*/*.rpm "$top"/SRPMS/*.src.rpm "$out/"
	(cd "$build" && rpm2cpio "$top"/RPMS/*/"$name"-*.rpm | cpio -idm --quiet)
}

deb_package() {
	local d=$build/deb source=resctrl-build-$kname name=resctrl-modules-$kname distribution f
	local tree=$d/$source-$PKG_VERSION

	mkdir -p "$d"
	tar -xzf "$tarball" -C "$d"
	mv "$d/resctrl-build-$PKG_VERSION" "$tree"
	cp "$tarball" "$d/${source}_$PKG_VERSION.orig.tar.gz"
	mkdir -p "$tree/debian/source"
	# shellcheck source=/dev/null
	distribution=$(. /etc/os-release && echo "${VERSION_CODENAME:-unstable}")
	for f in control changelog rules postinst postrm; do
		render "$here/debian/$f.in" "$tree/debian/$f" "${values[@]}" NAME="$name" SOURCE="$source" \
			KERNEL_DEPENDS="$kernel_dep" KERNEL_BUILD_DEPENDS="$build_dep" DISTRIBUTION="$distribution" \
			CHANGELOG_DATE="$(LC_ALL=C date -u -R -d "@$SOURCE_DATE_EPOCH")"
	done
	chmod 755 "$tree/debian/rules"
	cp "$here/debian/copyright" "$here/debian/docs" "$tree/debian/"
	cp "$w/buildinfo.env" "$tree/debian/BUILDINFO"
	cp "$here/debian/source/format" "$tree/debian/source/"
	(cd "$tree" && dpkg-buildpackage -us -uc -j"$jobs")
	cp "$d"/*.deb "$d"/*.dsc "$d"/*.orig.tar.gz "$d"/*.debian.tar.* "$out/"
	dpkg-deb -x "$d/${name}_$PKG_VERSION-1_amd64.deb" "$build"
}

if [[ $family == apt ]]; then
	deb_package
else
	rpm_package
fi
# The packaged module, for the same checks as a plain build.
module=$(find "$build${MODDIR}/$KVER" -name "$RESCTRL_MODNAME.ko")
[[ -f $module ]] || die "the binary package holds no $RESCTRL_MODNAME.ko"
cp "$module" "$w/out/$RESCTRL_MODNAME.ko"
ls -l "$out"
