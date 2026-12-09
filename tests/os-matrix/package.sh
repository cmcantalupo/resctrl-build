#!/bin/bash
# SPDX-License-Identifier: GPL-2.0
# Run by build.sh as root in an ubuntu:26.04 container, after build.sh has
# exported the row's test-host target (docker/<label>/Dockerfile) into /w.
# Turns the row in /w into .deb files under /w/debs for an Ubuntu 26.04 host:
#   PACK=official  the distribution's own linux-image/linux-modules .debs and
#                  resctrl-modules-<kver> with the module;
#   PACK=repack    resctrl-build-testkernel-<kver>: the kernel and modules from
#                  the distribution's packages, plus the module.
set -euo pipefail

: "${PKG_VERSION:?}"
w=/w
# shellcheck disable=SC2317  # invoked by the EXIT trap
give_back() {
	local rc=$?

	[[ -n ${HOST_UID:-} ]] && chown -R "$HOST_UID:${HOST_GID:-$HOST_UID}" "$w"
	exit "$rc"
}
trap give_back EXIT
# shellcheck source=/dev/null
. "$w/buildinfo.env"
: "${RESCTRL_MODNAME:?}"
[[ ${BUILD:-} == ok ]] || { echo "package.sh: $RESCTRL_MODNAME did not build" >&2; exit 1; }

debs=$w/debs
root=$w/deb-root
mods=$root/usr/lib/modules/$KVER
rm -rf "$debs" "$root"
mkdir -p "$debs" "$root/DEBIAN"
# Package names allow only [a-z0-9.+-].
name=$(tr '[:upper:]' '[:lower:]' <<<"$KVER" | sed 's/[^a-z0-9.+-]/-/g')

first() {
	local f

	for f in "$@"; do
		[[ -f $f ]] && { echo "$f"; return; }
	done
	return 1
}

# The hook calls of scripts/package/builddeb, plus depmod: RPMs and our
# cleanup below leave no modules.dep.
kernel_script() {
	cat <<-EOF
	#!/bin/sh
	set -e
	export DEB_MAINT_PARAMS="\$*"
	export INITRD=Yes
	EOF
	[[ $1 == postinst ]] && echo "[ \"\$1\" = configure ] && depmod -a $KVER"
	cat <<-EOF
	hookdirs=
	for dir in /etc/kernel /usr/share/kernel; do
		test -d "\$dir/$1.d" || continue
		hookdirs="\$hookdirs \$dir/$1.d"
	done
	hookdirs="\${hookdirs# }"
	test -n "\$hookdirs" && run-parts --arg="$KVER" --arg="/boot/vmlinuz-$KVER" \$hookdirs
	EOF
	if [[ $1 == postrm ]]; then
		cat <<-EOF
		if [ "\$1" = remove ] || [ "\$1" = purge ]; then
			rm -f /usr/lib/modules/$KVER/modules.*
			rmdir --ignore-fail-on-non-empty /usr/lib/modules/$KVER 2>/dev/null || true
		fi
		EOF
	fi
	echo "exit 0"
}

if [[ $PACK == official ]]; then
	pkg=resctrl-modules-$name
	depends=linux-modules-$KVER
	desc="$RESCTRL_MODNAME for the $LABEL kernel $KVER (test build)"
	cp "$w"/pkgs/*.deb "$debs/"
	# shellcheck disable=SC2016  # $1 of the maintainer script
	printf '#!/bin/sh\nset -e\n[ "$1" = configure ] && depmod -a %s\nexit 0\n' "$KVER" > "$root/DEBIAN/postinst"
	printf '#!/bin/sh\nset -e\n[ -d /usr/lib/modules/%s/kernel ] && depmod -a %s\nexit 0\n' "$KVER" "$KVER" > "$root/DEBIAN/postrm"
else
	pkg=resctrl-build-testkernel-$name
	depends=kmod
	desc="$LABEL kernel $KVER with $RESCTRL_MODNAME (test build)"
	mkdir -p "$mods" "$root/boot"
	for d in "$w/stage/lib/modules/$KVER" "$w/stage/usr/lib/modules/$KVER"; do
		[[ -d $d ]] && cp -a "$d/." "$mods/"
	done
	install -m 644 "$(first "$w/stage/boot/vmlinuz-$KVER" "$mods/vmlinuz")" "$root/boot/vmlinuz-$KVER"
	install -m 644 "$(first "$w/stage/boot/config-$KVER" "$mods/config")" "$root/boot/config-$KVER"
	# The kernel runs this to load modules on demand; Fedora's is /usr/bin/modprobe.
	mp=$(sed -n 's/^CONFIG_MODPROBE_PATH="\(.*\)"$/\1/p' "$root/boot/config-$KVER")
	case ${mp:-/sbin/modprobe} in
	/sbin/modprobe | /usr/sbin/modprobe) ;;
	*)
		mkdir -p "$root$(dirname "$mp")"
		ln -s /usr/sbin/modprobe "$root$mp"
		;;
	esac
	# /boot is small on the test host; System.map stays with the modules.
	if [[ ! -f $mods/System.map ]] && sysmap=$(first "$w/stage/boot/System.map-$KVER"); then
		install -m 644 "$sysmap" "$mods/System.map"
	fi
	rm -f "$mods/vmlinuz" "$mods/.vmlinuz.hmac" "$mods/build" "$mods/source" \
		"$mods"/modules.{alias,alias.bin,builtin.alias.bin,builtin.bin,dep,dep.bin,devname,softdep,symbols,symbols.bin,weakdep}
	for s in preinst postinst prerm postrm; do
		kernel_script "$s" > "$root/DEBIAN/$s"
	done
fi
chmod 755 "$root"/DEBIAN/*
install -D -m 644 "$w/out/$RESCTRL_MODNAME.ko" "$mods/extra/$RESCTRL_MODNAME.ko"
install -D -m 644 "$w/buildinfo.env" "$root/usr/share/doc/$pkg/BUILDINFO"

cat > "$root/DEBIAN/control" <<EOF
Package: $pkg
Version: $PKG_VERSION
Architecture: amd64
Maintainer: ${MAINTAINER:-resctrl-build test build <root@localhost>}
Section: kernel
Priority: optional
Depends: $depends
Installed-Size: $(du -sk --exclude=DEBIAN "$root" | cut -f1)
Description: $desc
 Built by resctrl-build tests/os-matrix from ${IMAGE:-$LABEL} packages
 ($KERNEL_PKGS). For testing only.
EOF
dpkg-deb --root-owner-group --build "$root" "$debs/${pkg}_${PKG_VERSION}_amd64.deb"
rm -rf "$root"
ls -l "$debs"
