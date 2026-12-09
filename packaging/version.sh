#!/bin/bash
# SPDX-License-Identifier: GPL-2.0
# Usage: version.sh [<git checkout>]
# Prints the package version of the checkout's HEAD: X.Y.Z on a vX.Y.Z tag,
# X.Y.Z~rcN on a vX.Y.Z-rcN tag, otherwise <last vX.Y.Z or vX.Y.Z-rcN>+git<date>.<count>.g<hash>,
# so rpm and dpkg sort snapshots after the last release and before the next one.
# Uncommitted or untracked, not ignored files append .dirty.
set -euo pipefail

repo=${1:-.}
git -C "$repo" rev-parse --verify -q HEAD >/dev/null || { echo "version.sh: $repo has no commit" >&2; exit 1; }
[[ $(git -C "$repo" rev-parse --is-shallow-repository) == false ]] ||
	{ echo "version.sh: $repo is a shallow clone; fetch its full history and tags" >&2; exit 1; }

base=0
count=$(git -C "$repo" rev-list --count HEAD)
# Globs cannot express exactly vX.Y.Z or vX.Y.Z-rcN, so describe chooses among those tags by name.
# The nearest tag wins; a release beats a release candidate on the same commit.
mapfile -t all_tags < <(git -C "$repo" tag --merged HEAD --list 'v*' | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+(-rc[1-9][0-9]*)?$' || true)
if (( ${#all_tags[@]} )); then
	tag=$(git -C "$repo" describe --tags --abbrev=0 "${all_tags[@]/#/--match=}" HEAD)
	if [[ $tag == *-rc* ]]; then
		for t in $(git -C "$repo" tag --points-at "$tag^{commit}"); do
			[[ $t =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] && tag=$t
		done
	fi
	if [[ $tag =~ ^v([0-9]+\.[0-9]+\.[0-9]+)-rc([0-9]+)$ ]]; then
		base="${BASH_REMATCH[1]}~rc${BASH_REMATCH[2]}"
	else
		base=${tag#v}
	fi
	count=$(git -C "$repo" rev-list --count "$tag..HEAD")
fi
dirty=
[[ -z $(git -C "$repo" status --porcelain) ]] || dirty=.dirty
if (( count == 0 )) && [[ $base != 0 && -z $dirty ]]; then
	echo "$base"
else
	date=$(TZ=UTC git -C "$repo" show -s --format=%cd --date=format-local:%Y%m%d HEAD)
	echo "$base+git$date.$count.g$(git -C "$repo" rev-parse --short=12 HEAD)$dirty"
fi
