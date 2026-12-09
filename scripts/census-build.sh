#!/bin/bash
# SPDX-License-Identifier: GPL-2.0
# Usage: census-build.sh <label> <kdir> <stubs 0|1>
# Builds the spike with make -k and KBUILD_MODPOST_WARN=1 so every compile error
# and every undefined symbol is reported in one pass.
set -uo pipefail

label=$1 kdir=$2 stubs=$3
here=$(cd "$(dirname "$0")/.." && pwd)
modname=${RESCTRL_MODNAME:-$(sed -n 's/^RESCTRL_MODNAME ?= //p' "$here/Makefile")}
log=$here/logs/$label-stubs$stubs.log
mkdir -p "$here/logs"

cd "$here" || exit 1
make KDIR="$kdir" clean >/dev/null 2>&1
find upstream compat \( -name '*.o' -o -name '.*.cmd' \) -print0 | xargs -0 -r rm -f
make -k KDIR="$kdir" STUBS="$stubs" KBUILD_MODPOST_WARN=1 > "$log" 2>&1
rc=$?

echo "== $label stubs=$stubs make-exit=$rc"
echo "compile errors: $(grep -c ' error: ' "$log")"
echo "undefined syms: $(grep -c 'undefined!' "$log")"
ls -l "$modname.ko" 2>/dev/null || echo "no $modname.ko"
exit 0
