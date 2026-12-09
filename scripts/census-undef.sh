#!/bin/bash
# SPDX-License-Identifier: GPL-2.0
# Usage: census-undef.sh <kdir> [<extra Module.symvers>...]
# Lists symbols the module object needs that the target kernel does not export.
set -euo pipefail
export LC_ALL=C

kdir=$1; shift
here=$(cd "$(dirname "$0")/.." && pwd)
obj=$here/${RESCTRL_MODNAME:-$(sed -n 's/^RESCTRL_MODNAME ?= //p' "$here/Makefile")}.o
[[ -f $obj ]] || { echo "no $obj (compile failed?)" >&2; exit 1; }

nm -u "$obj" | awk '{print $2}' | sort -u > /tmp/resctrl-build.needed
cat "$kdir/Module.symvers" "$@" | awk '{print $2}' | sort -u > /tmp/resctrl-build.exported
comm -23 /tmp/resctrl-build.needed /tmp/resctrl-build.exported
# Exported, but only to named modules (EXPORT_SYMBOL_FOR_MODULES).
cat "$kdir/Module.symvers" "$@" | awk '$5 ~ /^module:/ {print $2, $5}' | sort -u |
	join - /tmp/resctrl-build.needed | sed 's/^/RESTRICTED /'
