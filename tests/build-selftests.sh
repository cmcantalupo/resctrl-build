#!/bin/bash
# SPDX-License-Identifier: GPL-2.0
# Usage: build-selftests.sh <linux-checkout> <rev> <out-dir>
#        build-selftests.sh --patch-id
# Builds the kernel's resctrl selftests with the filesystem adapter and pending
# iMC discovery fix, statically so the binary runs on hosts without a compiler.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)

patch_id() {
	(cd "$here" && sha256sum build-selftests.sh selftests-fstype.patch selftests-imc.patch) |
		sha256sum | cut -d' ' -f1
}

if [[ ${1:-} == --patch-id ]]; then
	patch_id
	exit 0
fi
linux=$1 rev=$2 out=$3

rm -rf "$out"
mkdir -p "$out"
git -C "$linux" archive "$rev" tools/testing/selftests/resctrl \
	tools/testing/selftests/lib.mk tools/testing/selftests/kselftest.h \
	tools/testing/selftests/kselftest_harness.h tools/testing/selftests/kselftest \
	tools/include tools/scripts scripts/subarch.include | tar -x -C "$out"
patch -d "$out" -p1 --fuzz=0 < "$here/selftests-fstype.patch"
imc_patch=$here/selftests-imc.patch
if patch -d "$out" -p1 --fuzz=0 --batch --forward --dry-run < "$imc_patch" >/dev/null 2>&1; then
	patch -d "$out" -p1 --fuzz=0 --batch --forward < "$imc_patch"
elif patch -d "$out" -p1 --fuzz=0 --batch --reverse --dry-run < "$imc_patch" >/dev/null 2>&1; then
	echo "iMC discovery fix already present"
else
	echo "iMC discovery patch conflicts with $rev; review before building" >&2
	exit 1
fi
make -C "$out/tools/testing/selftests/resctrl" USERLDFLAGS=-static
cp "$out/tools/testing/selftests/resctrl/resctrl_tests" "$out/"
git -C "$linux" describe --tags --always "$rev" > "$out/resctrl_tests.rev"
patch_id > "$out/resctrl_tests.patch-id"
echo "built $out/resctrl_tests from $(cat "$out/resctrl_tests.rev")"
