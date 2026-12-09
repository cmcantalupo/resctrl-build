#!/bin/bash
# SPDX-License-Identifier: GPL-2.0
# Usage: dist.sh <source tree> <out dir> [<version>]
# Run by make dist, under the source lock and after the source-state check.
# Writes <out dir>/resctrl-build-<version>.tar.gz: the tree's tracked and
# untracked, not ignored files, plus the synchronized sources, their state and
# a PROVENANCE file. The tarball builds with make AUTO_SYNC=0 alone: no network,
# Linux checkout or kernel source. The kernfs in it matches only the kernel
# release it was synchronized for. RESCTRL_BUILD_COMMIT and SOURCE_DATE_EPOCH
# override the recorded commit and the archive timestamps.
set -euo pipefail

die() {
	echo "dist.sh: $*" >&2
	exit 1
}

(( $# >= 2 && $# <= 3 )) || die "usage: dist.sh <source tree> <out dir> [<version>]"
root=$(cd "$1" && pwd)
mkdir -p "$2"
out=$(cd "$2" && pwd)
version=${3:-}
python=${RESCTRL_BUILD_PYTHON:-python3}
[[ $(git -C "$root" rev-parse --show-toplevel 2>/dev/null) == "$root" ]] ||
	die "$root is not the top of a git work tree; it selects the files to include"
[[ -n $version ]] || version=$(bash "$root/packaging/version.sh" "$root")
[[ $version =~ ^[0-9][A-Za-z0-9.+~]*$ ]] || die "invalid version: $version"
commit=${RESCTRL_BUILD_COMMIT:-$(git -C "$root" rev-parse -q --verify HEAD || echo unknown)}
epoch=${SOURCE_DATE_EPOCH:-$(git -C "$root" show -s --format=%ct HEAD 2>/dev/null || date +%s)}
name=resctrl-build-$version

tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
{
	echo "version: $version"
	echo "commit: $commit"
	echo "resctrl: $(sed -n 1p "$root/upstream/UPSTREAM_TAG") $(sed -n 2p "$root/upstream/UPSTREAM_TAG")"
	sed -n '3,$p' "$root/upstream/UPSTREAM_TAG"
	echo "pending patches:"
	sed 's/^/  /' "$root/upstream/PENDING_PATCHES"
} > "$tmp/PROVENANCE"

{
	git -C "$root" ls-files -z -co --exclude-standard
	# Exactly the published sync outputs, not Kbuild objects beside them.
	"$python" - "$root/.source-state.json" <<-'PY'
	import json, sys
	sys.stdout.write("".join(name + "\0" for name in json.load(open(sys.argv[1]))["generated"]))
	PY
	printf '%s\0' .source-state.json .source-sync.lock
} | sort -zu > "$tmp/files"
grep -qzx PROVENANCE "$tmp/files" && die "$root/PROVENANCE would hide the generated one"

tar -cf "$tmp/$name.tar" --format=gnu --owner=0 --group=0 --numeric-owner \
	--mtime="@$epoch" --transform="s,^,$name/," \
	-C "$root" --null --no-recursion -T "$tmp/files" -C "$tmp" PROVENANCE
gzip -n -9 < "$tmp/$name.tar" > "$out/$name.tar.gz.tmp"
mv "$out/$name.tar.gz.tmp" "$out/$name.tar.gz"
echo "$out/$name.tar.gz"
