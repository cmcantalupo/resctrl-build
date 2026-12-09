#!/bin/bash
# SPDX-License-Identifier: GPL-2.0
# Usage: buildinfo.sh <dnf|tdnf|zypper|apt> <kernel packages directory>
# Prints a row's build record (buildinfo.env: KEY=value lines in shell
# quoting) for the docker/<label>/Dockerfile builds; the keys below are the
# record's only definition. Run in the build container after make sync. The
# environment names the row (LABEL, IMAGE, PACK), the kernel (KVER, KDIR,
# MODDIR) and the module (RESCTRL_MODNAME, FORCE_TASK_MAP, FORCE_PMT_DVSEC);
# RESCTRL_BUILD_REV, when set, is the source revision instead of git describe
# of the source, which a linked worktree's build context cannot run;
# package builds add PKG_VERSION and RESCTRL_BUILD_COMMIT. The caller appends
# BUILD=ok once the build has succeeded. Read by packaging/install-test.sh,
# tests/ci/build.sh and the test-host matrix (tests/os-matrix: package.sh,
# run-target.sh, target.sh); packages carry it as BUILDINFO.
set -euo pipefail

family=$1
pkgs=$2
: "${LABEL:?}" "${KVER:?}" "${KDIR:?}" "${MODDIR:?}" "${RESCTRL_MODNAME:?}"
src=$(cd "$(dirname "$0")/.." && pwd)
tag=$src/upstream/UPSTREAM_TAG
[[ -f $tag ]] || { echo "buildinfo.sh: no $tag; run make sync first" >&2; exit 1; }

info() {
	printf '%s=%q\n' "$1" "$2"
}

kernel_cc() {
	local f cc
	for f in "$KDIR/include/config/auto.conf" "$KDIR/.config"; do
		[[ -r $f ]] || continue
		if cc=$(sed -n 's/^CONFIG_CC_VERSION_TEXT=["'\'']\{0,1\}\(.*[^"'\'']\)["'\'']\{0,1\}$/\1/p' "$f" | head -n 1) && [[ -n $cc ]]; then
			printf '%s\n' "$cc"
			return
		fi
	done
}

info LABEL "$LABEL"
info IMAGE "${IMAGE:-}"
info FAMILY "$family"
info PACK "${PACK:-repack}"
info KVER "$KVER"
info KDIR "$KDIR"
info MODDIR "$MODDIR"
info KERNFS "$(sed -n 's/^kernfs: //p' "$tag")"
info KERNEL_PKGS "$(cd "$pkgs" && echo *)"
info KERNEL_CC "$(kernel_cc)"
info CC_VERSION "$("${CC:-gcc}" --version | head -1)"
if grep -qw intel_pmt_get_regions_by_feature "$KDIR/Module.symvers"; then
	info AET "PMT feature-group API"
else
	info AET "PCI DVSEC"
fi
info RESCTRL_BUILD_REV "${RESCTRL_BUILD_REV:-$(git -C "$src" describe --always --dirty 2>/dev/null || true)}"
info RESCTRL_MODNAME "$RESCTRL_MODNAME"
info FORCE_TASK_MAP "${FORCE_TASK_MAP:-0}"
info FORCE_PMT_DVSEC "${FORCE_PMT_DVSEC:-0}"
info UPSTREAM "$(sed -n 1p "$tag")"
info KERNFS_SOURCE "$(sed -n 's/^kernfs-source: //p' "$tag")"
if [[ -n ${PKG_VERSION:-} ]]; then
	info PKG_VERSION "$PKG_VERSION"
	info RESCTRL_BUILD_COMMIT "${RESCTRL_BUILD_COMMIT:-}"
fi
