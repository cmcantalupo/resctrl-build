#!/bin/bash
# SPDX-License-Identifier: GPL-2.0
# Usage: build.sh [-j <jobs>] [--build-only] [--only <label>[,<label>...]] <linux> <out-dir>
#        build.sh --list
# For each distribution row (packaging/targets.sh), builds the test-host target
# of docker/<label>/Dockerfile with BuildKit (docker buildx build --no-cache):
# the module against the distribution's current kernel, built with its own
# compiler, with that kernel's packages and their unpacked files. Then repacks
# kernel and module as .deb files for an Ubuntu 26.04 test host (package.sh;
# see run-target.sh). Also builds the static resctrl selftests once, from
# <linux> (a torvalds/linux checkout with tags), into <out-dir>/selftests.
# UPSTREAM_REV (default the Makefile's LINUX_REV) is their revision, and the
# module's LINUX_REV, which each build fetches from torvalds/linux on GitHub:
# a tag or a full commit hash, which <linux> must have too. Only the default
# revision is checked against the Makefile's LINUX_COMMIT.
# ROW_<label>_IMAGE and ROW_<label>_VERSION set a row's BASE_IMAGE and KVER.
# --build-only builds the module target only: no selftests and no .deb files
# (no bootable row).
# The native packages are built by docker/<label>/Dockerfile only.
# PKG_VERSION (default packaging/version.sh) and MAINTAINER (default git
# config, else the first AUTHORS entry) describe the .deb files.
# BUILD_JOBS bounds compiler workers; FORCE_TASK_MAP and FORCE_PMT_DVSEC
# exercise fallback paths. RESCTRL_BUILD_REV is the checkout's git describe,
# also from a linked worktree. The builds run on the current buildx builder,
# or on BUILDX_BUILDER; build.sh never prunes it. Proxy variables are passed
# by name.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
src=$(cd "$here/../.." && pwd -P)
DOCKER=${DOCKER:-docker}
# The Makefile's commit pin goes with the Makefile's revision only.
pin_commit=
if [[ -z ${UPSTREAM_REV:-} ]]; then
        pin_commit=$(sed -n 's/^LINUX_COMMIT ?= //p' "$src/Makefile")
fi
export UPSTREAM_REV=${UPSTREAM_REV:-$(sed -n 's/^LINUX_REV ?= //p' "$src/Makefile")}
modname=$(sed -n 's/^RESCTRL_MODNAME ?= //p' "$src/Makefile")
# shellcheck source=/dev/null
rows=() && . "$src/packaging/targets.sh"

refuse() {
	echo "$*" >&2
	exit 2
}

jobs=1 only='' build_only=0
while (( $# )); do
	case $1 in
	-j) jobs=$2; shift ;;
	--build-only) build_only=1 ;;
	--packages) refuse '--packages is gone: build the packages with docker/<label>/Dockerfile (CONTRIBUTING.md)' ;;
	--only) only=$2; shift ;;
	--list)
		printf '%s\n' "${rows[@]}" | awk -F'|' '{ printf "%-16s %s\n", $1, $2 }'
		exit 0 ;;
	-*) refuse "unknown option $1" ;;
	*) break ;;
	esac
	shift
done
(( $# == 2 )) || { sed -n '3,4s/^# //p' "$0" >&2; exit 2; }
[[ $jobs =~ ^[1-9][0-9]*$ ]] || refuse 'jobs must be a positive integer'
if [[ -n $only ]]; then
	IFS=, read -ra labels <<<"$only"
	for label in "${labels[@]}"; do
		found=0
		for r in "${rows[@]}"; do [[ ${r%%|*} != "$label" ]] || found=1; done
		(( found )) || refuse "unknown row: $label"
	done
fi
# The rows build as users build them: the Dockerfile's toolchain, the kernel's
# own kernfs source and the Makefile's module name.
for r in "${rows[@]}"; do
	for v in KERNFS PKGS CC; do
		n=ROW_${r%%|*}_$v
		[[ -z ${!n:-} ]] ||
			refuse "$n is gone: rows build with docker/${r%%|*}/Dockerfile as it is; for another kernfs or compiler, build on a host (make KERNFS_REV= CC=, docs/building.md)"
	done
done
[[ -z ${RESCTRL_MODNAME:-} || $RESCTRL_MODNAME == "$modname" ]] ||
	refuse "RESCTRL_MODNAME=$RESCTRL_MODNAME: the Dockerfiles build the Makefile's $modname"
[[ -z ${BUILD_JOBS:-} || $BUILD_JOBS =~ ^[1-9][0-9]*$ ]] || refuse 'invalid BUILD_JOBS'
for flag in FORCE_TASK_MAP FORCE_PMT_DVSEC; do
	[[ ${!flag:-0} == [01] ]] || refuse "invalid $flag"
done
# Each build fetches UPSTREAM_REV as scripts/select-source.py does: a tag or a
# full commit hash, not a branch, an abbreviated hash or an expression.
if [[ $UPSTREAM_REV =~ ^([0-9a-f]{40}|[0-9a-f]{64})$ ]]; then
	upstream_ref=$UPSTREAM_REV
elif [[ ! $UPSTREAM_REV =~ ^[0-9a-f]{7,39}$ ]] && git check-ref-format "refs/tags/$UPSTREAM_REV"; then
	upstream_ref=refs/tags/$UPSTREAM_REV
else
	refuse "UPSTREAM_REV=$UPSTREAM_REV: each build fetches it from torvalds/linux on GitHub, so use a tag or a full commit hash"
fi
linux=$(cd "$1" && pwd)
out=$(realpath -m -- "$2")
# The checkout is the build context: earlier rows' output must stay out of it.
if [[ $out == "$src" || $out == "$src"/* ]]; then
	rel=${out#"$src"} && rel=${rel#/}
	if [[ -z $rel ]] || ! grep -qxF -e "/${rel%%/*}" -e "/${rel%%/*}/" "$src/.dockerignore"; then
		refuse "$out is in the build context: use a directory outside $src, or under one that .dockerignore leaves out (/out)"
	fi
fi
git -C "$linux" rev-parse -q --verify "$upstream_ref^{commit}" >/dev/null ||
	{ echo "$linux has no tag or full commit $UPSTREAM_REV" >&2; exit 1; }
"$DOCKER" buildx version >/dev/null 2>&1 || { echo 'build.sh needs BuildKit: the Docker buildx plugin' >&2; exit 1; }
mkdir -p "$out"

# Proxies by name only: docker takes the values from the environment.
proxy_env=() args=(--build-arg "LINUX_REV=$UPSTREAM_REV"
	--build-arg "FORCE_TASK_MAP=${FORCE_TASK_MAP:-0}" --build-arg "FORCE_PMT_DVSEC=${FORCE_PMT_DVSEC:-0}")
[[ -z $pin_commit ]] || args+=(--build-arg "LINUX_COMMIT=$pin_commit")
[[ -z ${BUILD_JOBS:-} ]] || args+=(--build-arg "BUILD_JOBS=$BUILD_JOBS")
# The build record's revision from the checkout: a linked worktree's .git names
# a directory outside the build context.
build_rev=$(git -C "$src" describe --always --dirty 2>/dev/null || true)
[[ -z $build_rev ]] || args+=(--build-arg "RESCTRL_BUILD_REV=$build_rev")
for v in http_proxy https_proxy no_proxy HTTP_PROXY HTTPS_PROXY NO_PROXY; do
	[[ -n ${!v:-} ]] || continue
	proxy_env+=(-e "$v")
	args+=(--build-arg "$v")
done

if (( !build_only )); then
	PKG_VERSION=${PKG_VERSION:-$(bash "$src/packaging/version.sh" "$src")}
	if [[ -z ${MAINTAINER:-} ]]; then
		name=$(git -C "$src" config user.name || true)
		email=$(git -C "$src" config user.email || true)
		MAINTAINER="$name <$email>"
		[[ -n $name && -n $email ]] || MAINTAINER=$(sed -n 1p "$src/AUTHORS")
	fi
	export PKG_VERSION MAINTAINER
fi
ids=(-e HOST_UID="$(id -u)" -e HOST_GID="$(id -g)")

selected() {
	[[ -z $only || ,$only, == *,$1,* ]]
}

# The source copy: tracked and untracked files, without ignored ones.
copy_src() {
	(cd "$src" && git ls-files -z -co --exclude-standard |
		tar --null --ignore-failed-read -T - -cf -) | tar -xf - -C "$1"
}

build_selftests() {
	local w=$out/selftests

	[[ -x $w/resctrl_tests && $(cat "$w/resctrl_tests.rev" 2>/dev/null) == \
		$(git -C "$linux" describe --tags --always "$UPSTREAM_REV") && \
		$(cat "$w/resctrl_tests.patch-id" 2>/dev/null) == \
		$("$src/tests/build-selftests.sh" --patch-id) ]] && return
	mkdir -p "$w"
	# shellcheck disable=SC2016  # expanded in the container
	"$DOCKER" run --rm "${proxy_env[@]}" "${ids[@]}" -v "$out:/o" -v "$linux:/linux:ro" \
		-v "$src/tests:/tests:ro" -e UPSTREAM_REV -e GIT_CONFIG_COUNT=1 \
		-e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0='*' ubuntu:26.04 bash -c '
		set -e
		trap "chown -R \$HOST_UID:\$HOST_GID /o/selftests" EXIT
		export DEBIAN_FRONTEND=noninteractive
		apt-get update && apt-get install -y --no-install-recommends build-essential git patch
		/tests/build-selftests.sh /linux "$UPSTREAM_REV" /o/selftests' > "$out/selftests.log" 2>&1
}

# The row's Dockerfile from the checkout, exported into $w/export, then moved
# to where package.sh and run-target.sh read it.
build_row() {
	local label=$1 w=$out/$1 target=test-host pin
	local -a row=("${args[@]}")

	pin=ROW_${label}_IMAGE
	[[ -z ${!pin:-} ]] || row+=(--build-arg "BASE_IMAGE=${!pin}")
	pin=ROW_${label}_VERSION
	[[ -z ${!pin:-} ]] || row+=(--build-arg "KVER=${!pin}")
	(( !build_only )) || target=module
	if [[ -e $w ]]; then
		[[ -f $w/.os-matrix ]] || { echo "$w exists and is not a build.sh row" >&2; return 1; }
		rm -rf "$w"
	fi
	mkdir -p "$w/src"
	touch "$w/.os-matrix"
	copy_src "$w/src"
	{
		"$DOCKER" buildx build --no-cache --progress=plain -f "$src/docker/$label/Dockerfile" \
			--target "$target" "${row[@]}" --output "type=local,dest=$w/export" "$src" &&
		if (( build_only )); then
			mkdir "$w/out" && mv "$w/export/$modname.ko" "$w/out/" &&
				mv "$w/export/buildinfo-$label.env" "$w/buildinfo.env"
		else
			mv "$w"/export/{out,pkgs,stage,buildinfo.env} "$w/"
		fi && rmdir "$w/export"
	} > "$w/build.log" 2>&1 || return 1
	(( !build_only )) || return 0
	"$DOCKER" run --rm "${ids[@]}" -e PKG_VERSION -e MAINTAINER -v "$w:/w" \
		-v "$here:/os-matrix:ro" ubuntu:26.04 \
		bash /os-matrix/package.sh > "$w/package.log" 2>&1
}

summary() {
	local label=$1 w=$out/$1 result

	if [[ -f $w/.ok ]]; then
		if (( build_only )); then
			result='build-only (not runtime qualified)'
		else
			result=$(cd "$w/debs" && echo *.deb)
		fi
	else
		result="FAIL, see $w/*.log"
	fi
	(
		KVER='?' AET='?' BUILD='?'
		# shellcheck source=/dev/null
		[[ -f $w/buildinfo.env ]] && . "$w/buildinfo.env"
		printf '| %-16s | %-34s | %-21s | %-6s | %s |\n' "$label" "$KVER" "$AET" "$BUILD" "$result"
	)
	[[ -f $w/.ok ]]
}

if (( !build_only )); then
	build_selftests || { echo "selftests did not build; see $out/selftests.log" >&2; exit 1; }
	echo "selftests: $out/selftests/resctrl_tests"
fi

running=0
for r in "${rows[@]}"; do
	IFS='|' read -r label image _ <<<"$r"
	selected "$label" || continue
	v=ROW_${label}_IMAGE
	image=${!v:-$image}
	echo "== $label ($image): $out/$label"
	( build_row "$label" && touch "$out/$label/.ok" ) &
	if (( ++running >= jobs )); then
		wait -n || true
		running=$((running - 1))
	fi
done
wait

printf '| %-16s | %-34s | %-21s | %-6s | %s |\n' Row Kernel AET Module Packages
printf '|%s|%s|%s|%s|%s|\n' ------------------ ------------------------------------ \
	----------------------- -------- ----------
rc=0
for r in "${rows[@]}"; do
	label=${r%%|*}
	selected "$label" || continue
	summary "$label" || rc=1
done
exit "$rc"
