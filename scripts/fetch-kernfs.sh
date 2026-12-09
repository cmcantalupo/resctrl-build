#!/bin/bash
# SPDX-License-Identifier: GPL-2.0
# Usage: fetch-kernfs.sh <dnf|tdnf|zypper|apt> <kernel release>
# Gets the distribution's source of exactly one kernel, the release as uname -r
# prints it, so that make takes the private kernfs from it (docs/building.md,
# Source selection). Install the kernel's devel or headers package first.
#   dnf     RHEL, Rocky, Fedora, Amazon Linux 2023: the source RPM of the
#           kernel's devel package. RHEL's tarball already has the
#           distribution's patches and is only extracted; Fedora and Amazon
#           Linux apply theirs in %prep, so the source is prepared with
#           rpmbuild -bp.
#   tdnf    Azure Linux 3.0: as RHEL, from the source repository.
#   zypper  SLES, openSUSE Leap: installs the kernel-source of the release;
#           make takes /usr/src/linux-<release without the flavor>.
#   apt     Debian, Ubuntu: installs the linux-source-<x.y> built from the same
#           source version as the headers; make extracts kernfs from it.
# dnf checks the source RPM's signature before it opens it
# (scripts/check-rpm-signature.sh, which has to sit beside this script); dnf
# download itself checks only the repository's checksum.
# dnf and tdnf write fs/kernfs and include/linux/kernfs.h, and a SOURCE file
# naming the source package and version, to SOURCE_CACHE/kernfs/<release>/
# (make's SOURCE_CACHE, by default .cache in this tree). Package installs run
# through sudo when not root. A version that has left the repositories fails
# with a pointer to the distribution's archive. RESCTRL_BUILD_SYSROOT stands
# in for / where /etc/os-release and /usr/src are read (tests).
set -euo pipefail

prog=${0##*/}

usage() {
	echo "Usage: $prog <dnf|tdnf|zypper|apt> <kernel release, as uname -r prints it>" >&2
	exit 2
}

die() {
	printf '%s: %s\n' "$prog" "$1" >&2
	shift
	(( $# == 0 )) || printf '  %s\n' "$@" >&2
	exit 1
}

note() {
	echo "$prog: $*" >&2
}

(( $# == 2 )) || usage
family=$1 kver=$2
case $family in
dnf | tdnf | zypper | apt) ;;
*) usage ;;
esac
# It names a cache directory, as in scripts/select-source.py.
[[ $kver =~ ^[A-Za-z0-9_.+~-]+$ && $kver != .* ]] || die "unexpected kernel release: $kver"

root=$(cd "$(dirname "$0")/.." && pwd)
sysroot=${RESCTRL_BUILD_SYSROOT:-}
cache=${SOURCE_CACHE:-$root/.cache}
[[ $cache == /* ]] || cache=$PWD/$cache
target=$cache/kernfs/$kver
os_id='' os_version=''
if [[ -f $sysroot/etc/os-release ]]; then
	# shellcheck source=/dev/null
	read -r os_id os_version < <(. "$sysroot/etc/os-release" && echo "${ID:-} ${VERSION_ID:-}")
fi

# The kernfs files that make copies (the same rule as scripts/sync-upstream.sh).
paths=()
[[ -f $root/scripts/manifest.txt ]] || die "no $root/scripts/manifest.txt"
while read -r src _; do
	if [[ $src == */kernfs* && $src != \#* ]]; then
		paths+=("$src")
	fi
done < "$root/scripts/manifest.txt"
(( ${#paths[@]} )) || die "the manifest lists no kernfs files"

has_kernfs() {
	local p
	for p in "${paths[@]}"; do
		[[ -f $1/$p ]] || return 1
	done
}

need() {
	local c missing=()
	for c; do
		command -v "$c" >/dev/null || missing+=("$c")
	done
	(( ${#missing[@]} == 0 )) || die "missing commands: ${missing[*]}"
}

as_root() {
	if (( EUID == 0 )); then
		"$@"
	elif command -v sudo >/dev/null; then
		sudo "$@"
	else
		die "$1 needs root: run as root, or install sudo"
	fi
}

# Where the distribution keeps versions that have left its repositories; empty
# where none is known. Takes the package's file name, name and version.
archive() {
	case $os_id in
	rocky)
		if [[ $3 =~ \.el([0-9]+)_([0-9]+) ]]; then
			echo "https://dl.rockylinux.org/vault/rocky/${BASH_REMATCH[1]}.${BASH_REMATCH[2]}/BaseOS/source/tree/Packages/${2:0:1}/"
		fi
		;;
	fedora) echo "https://kojipkgs.fedoraproject.org/packages/$2/${3%-*}/${3##*-}/src/$1" ;;
	azurelinux) echo "https://packages.microsoft.com/azurelinux/$os_version/prod/base/srpms/Packages/${2:0:1}/" ;;
	opensuse-leap)
		if [[ $os_version == 15.* ]]; then
			echo "https://download.opensuse.org/update/leap/$os_version/sle/noarch/"
		fi
		;;
	ubuntu) echo "https://launchpad.net/ubuntu/+archive/primary/+files/$1" ;;
	debian) echo "https://snapshot.debian.org/package/$2/$3/" ;;
	esac
}

# A version that has left the repositories: a pointer, never a fetch from the archive.
gone() {
	local what=$1 file=$2 name=$3 version=$4 use=$5 url hint=
	url=$(archive "$file" "$name" "$version")
	[[ -z $url ]] || hint="The distribution's archive may still have it: $url"
	die "$what for kernel $kver is not in the enabled repositories, or no longer: $file" \
		${hint:+"$hint"} \
		"$use" \
		"Or set KERNFS_REV to a directory with fs/kernfs and include/linux/kernfs.h of exactly this kernel's source."
}

tmp=$(mktemp -d)
stage=
cleanup() {
	# tdnf's installroot, written through sudo.
	if [[ -e $tmp/root ]] && (( EUID != 0 )); then
		sudo rm -rf -- "$tmp/root" || true
	fi
	rm -rf -- "$tmp" ${stage:+"$stage"}
}
trap cleanup EXIT

# Moves a complete kernfs into place, with its SOURCE file. Under the lock that
# scripts/select-source.py takes for the same directory: a concurrent run that
# published first is kept, and an incomplete directory is replaced, not nested in.
publish() {
	local name=$1 version=$2 old lock
	has_kernfs "$stage" || die "$name $version lacks some of: ${paths[*]}"
	printf '%s %s\n' "$name" "$version" > "$stage/SOURCE"
	chmod 755 "$stage"
	exec {lock}>"$target.lock"
	flock "$lock"
	if has_kernfs "$target" && [[ -s $target/SOURCE ]]; then
		exec {lock}>&-
		note "kernfs of $kver already in $target ($(< "$target/SOURCE"))"
		return
	fi
	if [[ -e $target || -L $target ]]; then
		old=$(mktemp -d "$cache/kernfs/.old-XXXXXX")
		mv "$target" "$old/"
		rm -rf -- "$old"
	fi
	mv -T "$stage" "$target"
	exec {lock}>&-
	stage=
	note "kernfs of $kver from $name $version: $target"
}

# RPM distributions: the source RPM of the installed devel package, or of the
# one the repositories have for this release.
fetch_rpm() {
	local kdir devel='' srpm='' method pattern='' name version
	local -a prep=()
	case $family:$os_id in
	dnf:rhel | dnf:rocky | dnf:almalinux | dnf:centos) method=extract pattern='linux-*.tar.*' ;;
	dnf:fedora) method=prep prep=(python3-rpm-macros openssl) ;;
	dnf:amzn) method=prep prep=(python3-rpm-macros python3-devel) ;;
	tdnf:azurelinux) method=extract pattern='kernel-*.tar.*' ;;
	*)
		die "no known kernel source layout for $family on ${os_id:-this distribution}." \
			"Set KERNFS_REV to a directory with fs/kernfs and include/linux/kernfs.h of exactly this kernel's source."
		;;
	esac
	if has_kernfs "$target" && [[ -s $target/SOURCE ]]; then
		note "kernfs of $kver already in $target ($(< "$target/SOURCE"))"
		return
	fi
	need rpm flock
	if [[ $family == dnf ]]; then
		dnf download --help >/dev/null 2>&1 || die "dnf download is missing: install dnf-plugins-core"
	fi
	if [[ $method == extract ]]; then
		need rpm2cpio cpio tar
	else
		need rpmbuild
		local p missing=()
		for p in "${prep[@]}"; do
			rpm -q "$p" >/dev/null 2>&1 || missing+=("$p")
		done
		(( ${#missing[@]} == 0 )) ||
			die "the kernel's %prep (rpmbuild -bp) needs: $family install ${missing[*]}"
	fi
	# The devel package names the source RPM: Amazon Linux's kernel6.12 and
	# Rocky's .0.1 rebuilds have their own.
	if [[ $family == dnf ]]; then
		kdir=/usr/src/kernels/$kver
	else
		kdir=/usr/src/linux-headers-$kver
	fi
	local rpm_info
	if rpm_info=$(rpm -qf --qf '%{NAME}-%{VERSION}-%{RELEASE}.%{ARCH} %{SOURCERPM}\n' \
		"$sysroot$kdir" 2>/dev/null); then
		read -r devel srpm <<<"$rpm_info" || true
	fi
	if [[ -z $srpm && $family == dnf ]]; then
		read -r devel srpm < <(dnf -q repoquery --whatprovides "kernel-devel-uname-r = $kver" \
			--qf '%{name}-%{version}-%{release}.%{arch} %{sourcerpm}\n' | awk NF | tail -1) || true
	fi
	if [[ -z $srpm ]]; then
		# Neither installed nor found (tdnf has no such query): the usual name.
		devel=''
		srpm=kernel-${kver%.x86_64}.src.rpm
	fi
	[[ $srpm =~ ^(.+)-([^-]+)-([^-]+)\.src\.rpm$ ]] || die "unexpected source RPM name: $srpm"
	name=${BASH_REMATCH[1]} version=${BASH_REMATCH[2]}-${BASH_REMATCH[3]}

	note "downloading $srpm"
	if [[ $family == dnf ]]; then
		# --source enables the source repositories.
		dnf -q download --source --destdir="$tmp" "${devel:-$name-$version}" >&2 || true
	else
		# tdnf does not download the source of an installed package (kernel-devel
		# brings the kernel in), so it runs in an empty installroot.
		as_root tdnf -y --installroot="$tmp/root" --releasever="$os_version" \
			--setopt=reposdir=/etc/yum.repos.d --enablerepo=azurelinux-official-base-source \
			--source --downloadonly --downloaddir="$tmp" install "$name-$version" >&2 || true
	fi
	[[ -f $tmp/$srpm ]] || gone "The source RPM" "$srpm" "$name" "$version" \
		"Put fs/kernfs and include/linux/kernfs.h from it into $target (on Fedora and Amazon Linux, from the tree that rpmbuild -bp prepares)."
	if [[ $family == dnf ]]; then
		[[ -f $root/scripts/check-rpm-signature.sh ]] || die "no $root/scripts/check-rpm-signature.sh"
		bash "$root/scripts/check-rpm-signature.sh" "$tmp/$srpm" >&2 ||
			die "the source RPM $srpm failed its signature check; nothing was extracted"
	fi

	mkdir -p "$cache/kernfs"
	stage=$(mktemp -d "$cache/kernfs/.fetch-XXXXXX")
	if [[ $method == extract ]]; then
		local tarballs
		(cd "$tmp" && rpm2cpio "$srpm" | cpio -idm --quiet "$pattern")
		tarballs=$(cd "$tmp" && { compgen -G "$pattern" || true; })
		[[ -n $tarballs && $tarballs != *$'\n'* ]] ||
			die "expected one $pattern in $srpm, found: ${tarballs:-none}"
		# tar runs the decompressor itself and fails obscurely without it (rockylinux:9 has no xz).
		case $tarballs in
		*.xz) need xz ;;
		*.bz2) need bzip2 ;;
		*.gz) need gzip ;;
		esac
		tar -xf "$tmp/$tarballs" -C "$stage" --strip-components=1 --wildcards \
			'*/fs/kernfs/*' '*/include/linux/kernfs.h'
	else
		local top=$tmp/top spec tree
		rpm -i --define "_topdir $top" "$tmp/$srpm" 2>&1 | { grep -v 'does not exist - using root$' || true; } >&2
		spec=$(compgen -G "$top/SPECS/*.spec" || true)
		[[ -n $spec && $spec != *$'\n'* ]] || die "expected one spec file in $srpm, found: ${spec:-none}"
		note "preparing $srpm with rpmbuild -bp"
		if ! rpmbuild -bp --nodeps --target=x86_64 --define "_topdir $top" "$spec" > "$tmp/prep.log" 2>&1; then
			tail -n 40 "$tmp/prep.log" >&2
			die "rpmbuild -bp failed for $srpm (the last lines of its log are above)"
		fi
		# The patched tree is linux-<release>; Amazon Linux also keeps a vanilla-<version> copy.
		tree=$(find "$top/BUILD" -maxdepth 4 -type d -name "linux-${kver%%+*}")
		[[ -n $tree && $tree != *$'\n'* ]] ||
			die "expected one prepared linux-${kver%%+*} tree from $srpm, found: ${tree:-none}"
		mkdir -p "$stage/fs" "$stage/include/linux"
		cp -a "$tree/fs/kernfs" "$stage/fs/"
		cp -a "$tree/include/linux/kernfs.h" "$stage/include/linux/"
	fi
	publish "$name" "$version"
}

# SUSE: kernel-source of the release. Its rebuild number can differ from the
# devel package's (kernel-default-devel 23.60.5, kernel-source 23.60.4).
fetch_zypper() {
	local base=$kver vr tree
	need zypper
	[[ $kver =~ ^(.+)-[a-z][a-z0-9_]*$ ]] && base=${BASH_REMATCH[1]}
	tree=$sysroot/usr/src/linux-$base
	# zypper translates the Type column ("Paket" in German).
	vr=$({ LC_ALL=C zypper -nq search -s --match-exact kernel-source || true; } |
		awk -F'|' '{ gsub(/ /, "") } $2 == "kernel-source" && $3 == "package" { print $4 }' |
		awk -v k="$base" '$0 == k || index($0, k ".") == 1' | sort -uV | tail -1)
	[[ -n $vr ]] || gone "kernel-source" "kernel-source-$base.*.noarch.rpm" kernel-source "$base" \
		"Install that RPM; make then takes $tree."
	as_root zypper -n install "kernel-source=$vr" >&2
	has_kernfs "$tree" || die "kernel-source $vr did not provide ${paths[*]} in $tree"
	note "kernfs of $kver from kernel-source $vr: $tree"
}

# Debian, Ubuntu: linux-source-<x.y> from the headers' source package version.
fetch_apt() {
	local headers=linux-headers-$kver fields show src_pkg='' src_ver='' upstream xy name='' n s tarball
	need apt-cache apt-get dpkg dpkg-query
	fields=$(dpkg-query -W -f '${db:Status-Abbrev}|${source:Package}|${source:Version}' "$headers" 2>/dev/null || true)
	if [[ $fields == ii* ]]; then
		IFS='|' read -r _ src_pkg src_ver <<<"$fields"
	else
		show=$(apt-cache show --no-all-versions "$headers" 2>/dev/null || true)
		s=$(sed -n 's/^Source: //p' <<<"$show" | head -1)
		src_pkg=${s%% *} src_ver=$(sed -n 's/^Version: //p' <<<"$show" | head -1)
		[[ $s =~ \((.+)\) ]] && src_ver=${BASH_REMATCH[1]}
	fi
	[[ -n $src_pkg && -n $src_ver ]] ||
		die "no package $headers: install the kernel's headers (after apt-get update)"
	upstream=${kver%%[-+]*}
	xy=$(sed -E 's/^([0-9]+\.[0-9]+).*/\1/' <<<"$upstream")
	# Ubuntu names it linux-source-6.8.0, Debian linux-source-6.12.
	for n in "linux-source-$upstream" "linux-source-$xy"; do
		show=$(apt-cache show --no-all-versions "$n=$src_ver" 2>/dev/null || true)
		s=$(sed -n 's/^Source: //p' <<<"$show" | head -1)
		if [[ -n $show && ${s%% *} == "$src_pkg" ]]; then
			name=$n
			break
		fi
	done
	n=linux-source-$upstream
	[[ $os_id != debian ]] || n=linux-source-$xy
	[[ -n $name ]] || gone "linux-source" "${n}_${src_ver}_all.deb" "$src_pkg" "$src_ver" \
		"Install that package (apt-get update may find it first); make then extracts kernfs from it."
	as_root apt-get install -y --allow-downgrades --no-install-recommends "$name=$src_ver" >&2
	tarball=$(dpkg -L "$name" | grep -E '^/usr/src/linux-source-[^/]*(/linux-source-[^/]*)?\.tar\.[^/]+$' | head -1 || true)
	[[ -n $tarball && -f $sysroot$tarball ]] || die "$name $src_ver installed no /usr/src/linux-source-*.tar.*"
	note "kernfs of $kver from $name $src_ver: make extracts it from $tarball"
}

case $family in
dnf | tdnf) fetch_rpm ;;
zypper) fetch_zypper ;;
apt) fetch_apt ;;
esac
