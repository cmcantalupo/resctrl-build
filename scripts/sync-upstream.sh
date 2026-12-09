#!/bin/bash
# SPDX-License-Identifier: GPL-2.0
# Usage: sync-upstream.sh <linux-checkout> [<rev> [<kernfs-rev>]]
# kernfs may come from a different revision, e.g. the target kernel's own, or
# from a directory holding fs/kernfs and include/linux/kernfs.h of a
# distribution's kernel source.
set -euo pipefail
# Keep shell queue ordering identical to the checksum helper's sorted paths.
export LC_ALL=C
# make passes its PYTHON; direct callers get python3.
python=${RESCTRL_BUILD_PYTHON:-python3}

usage() {
	echo "Usage: $0 <linux-checkout> [<rev> [<kernfs-rev>]]" >&2
	exit 2
}

baseline=linux
[[ $# -ge 1 && $# -le 3 && $1 != --* ]] || usage
linux=$1
rev=${2:-HEAD}
kernfs_rev=${3:-$rev}
source_linux=$linux
source_rev=$rev
here=$(cd "$(dirname "$0")/.." && pwd)

# Syntax-only usage errors above do not invalidate a previous sync. Every real
# attempt does, including unresolvable revisions. Never fall back to an old stamp.
# Lock contention refuses to start an attempt; it cannot invalidate a live build.
exec 9>"$here/.source-sync.lock"
flock --exclusive --nonblock 9 || { echo "Source sync/build already in progress" >&2; exit 1; }
printf '{"status":"in-progress"}\n' > "$here/.source-state.json"
stage=
finish() {
	rc=$?
	trap - EXIT
	if [[ $rc != 0 ]]; then
		printf '{"status":"failed"}\n' > "$here/.source-state.json"
	fi
	[[ -z $stage ]] || rm -rf -- "$stage"
	exit "$rc"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP

source_rev=$(git -C "$source_linux" rev-parse --verify "$source_rev^{commit}")
if [[ -d $kernfs_rev ]]; then
	kernfs_rev=$(cd "$kernfs_rev" && pwd)
else
	kernfs_rev=$(git -C "$linux" rev-parse --verify "$kernfs_rev^{commit}")
fi

stage=$(mktemp -d "$here/.source-stage.XXXXXX")
"$python" "$here/scripts/check-source-state.py" prepare "$here" "$stage" \
	"$baseline" "$source_linux" "$source_rev" "$linux" "$kernfs_rev"
out=$stage/upstream
files=()
kernfs_code=()
kernfs_header=
while read -r src dst; do
	[[ -z $src || $src == \#* ]] && continue
	repo=$source_linux
	r=$source_rev
	if [[ $src == */kernfs* ]]; then
		repo=$linux
		r=$kernfs_rev
		[[ $src != fs/kernfs/*.c ]] || kernfs_code+=("$src")
	fi
	mkdir -p "$(dirname "$out/$dst")"
	if [[ -d $r ]]; then
		cp "$r/$src" "$out/$dst"
	else
		git -C "$repo" show "$r:$src" > "$out/$dst"
	fi
	[[ $src != include/linux/kernfs.h ]] || kernfs_header=$out/$dst
	files+=("$out/$dst")
done < "$stage/scripts/manifest.txt"
[[ -n $kernfs_header ]] || { echo "The manifest copies no include/linux/kernfs.h" >&2; exit 1; }

# 633488947ef6 (v6.15) made kernfs_node::parent RCU-protected and renamed it.
# Probe the copied header, not history: the source cache is shallow.
if grep -q '\b__parent;' "$kernfs_header"; then
	export RESCTRL_BUILD_KERNFS_PRE_RCU_PARENT=0
else
	export RESCTRL_BUILD_KERNFS_PRE_RCU_PARENT=1
fi
"$python" "$stage/scripts/rename.py" "${files[@]}"

for p in "$stage"/patches/*.patch; do
	[[ -e $p ]] || continue
	patch -d "$stage" -p1 --fuzz=0 --batch --forward --no-backup-if-mismatch < "$p"
done

# Pending Linux changes are not permanent module-integration patches. Check
# the entire patch before modifying anything: mixed/partial application must
# fail, not leave a half-applied change or silently suppress a conflict.
: > "$out/PENDING_PATCHES"
for p in "$stage"/patches/pending/*.patch; do
	[[ -e $p ]] || continue
	if patch -d "$stage" -p1 --fuzz=0 --batch --forward --dry-run < "$p" >/dev/null 2>&1; then
		patch -d "$stage" -p1 --fuzz=0 --batch --forward --no-backup-if-mismatch < "$p"
		state=applied
	elif patch -d "$stage" -p1 --fuzz=0 --batch --forward --reverse --dry-run < "$p" >/dev/null 2>&1; then
		state=in-baseline
	else
		echo "Pending patch does not apply cleanly and is not fully present: ${p#"$stage/"}" >&2
		echo "Review the source change and update or remove the pending patch." >&2
		exit 1
	fi
	echo "$state: ${p#"$stage/"}"
	printf '%s %s %s\n' "$state" "${p#"$stage/"}" "$(sha256sum "$p" | cut -d ' ' -f1)" >> "$out/PENDING_PATCHES"
done

# Validate the stub's source assumptions after every transformation and patch.
# This checks imported code without rewriting it; failure leaves no build stamp.
"$python" "$stage/scripts/check-kernfs-compat.py" "$out"

# What a kernfs directory came from, as "<package> <version>": the SOURCE file
# that scripts/fetch-kernfs.sh or make's linux-source extraction writes, else
# the one package that owns its fs/kernfs/*.c files (SUSE kernel-source; its
# kernel-devel may own headers there), else unknown (a self-built kernel's
# tree, or a directory set up by hand).
kernfs_source() {
	local dir=$1 line owners paths=() f
	local valid='^[[:alnum:]][[:alnum:]._+~:^-]* [[:alnum:]][[:alnum:]._+~:^-]*$'
	if [[ -e $dir/SOURCE ]]; then
		IFS= read -r line < "$dir/SOURCE" || true
		[[ $line =~ $valid ]] || { echo "$dir/SOURCE does not hold '<package> <version>'" >&2; return 1; }
		echo "$line"
		return
	fi
	for f in "${kernfs_code[@]}"; do
		paths+=("$dir/$f")
	done
	if (( ${#paths[@]} )) && command -v rpm >/dev/null &&
		owners=$(rpm -qf --qf '%{NAME} %{VERSION}-%{RELEASE}\n' "${paths[@]}" 2>/dev/null); then
		owners=$(sort -u <<<"$owners")
		if [[ $owners =~ $valid ]]; then
			echo "$owners"
			return
		fi
	fi
	if (( ${#paths[@]} )) && command -v dpkg-query >/dev/null &&
		owners=$(dpkg-query -S "${paths[@]}" 2>/dev/null); then
		owners=$(cut -d: -f1 <<<"$owners" | sort -u)
		# One package: not "a, b: path" or a diversion line.
		if [[ $owners =~ ^[[:alnum:]][[:alnum:].+:-]*$ ]] &&
			line=$(dpkg-query -W -f '${Package} ${Version}' "$owners" 2>/dev/null) && [[ $line =~ $valid ]]; then
			echo "$line"
			return
		fi
	fi
	echo unknown
}

git -C "$source_linux" describe --tags --always "$source_rev" > "$out/UPSTREAM_TAG"
echo "$source_rev" >> "$out/UPSTREAM_TAG"
if [[ -d $kernfs_rev ]]; then
	kernfs_from=$(kernfs_source "$kernfs_rev")
	echo "kernfs: $(basename "$kernfs_rev")" >> "$out/UPSTREAM_TAG"
else
	kernfs_from="git $kernfs_rev"
	echo "kernfs: $(git -C "$linux" describe --tags --always "$kernfs_rev")" >> "$out/UPSTREAM_TAG"
fi
echo "kernfs-source: $kernfs_from" >> "$out/UPSTREAM_TAG"
echo "baseline: $baseline" >> "$out/UPSTREAM_TAG"
# select-source.py passes the target kernel that the kernfs selection was made for.
[[ -z ${RESCTRL_BUILD_TARGET_RELEASE:-} ]] || echo "target: $RESCTRL_BUILD_TARGET_RELEASE" >> "$out/UPSTREAM_TAG"
"$python" "$stage/scripts/check-source-state.py" publish "$here" "$stage"
echo "synced ${#files[@]} files from $(head -1 "$here/upstream/UPSTREAM_TAG")"
