#!/bin/bash
# SPDX-License-Identifier: GPL-2.0
# Usage: build.sh <os-matrix-label> <0|1: force fallback paths|package>
# Trusted CI only. No machine-specific input paths belong in workflows.
# Builds the row's docker/<label>/Dockerfile, the file users build, without
# cache in a builder that only this CI uses: resctrl-build-ci. On a hosted
# runner the builder starts empty; one on a persistent machine keeps the base
# images and the upstream Linux cache, and each job prunes what no build in
# it used for a day.
# 0|1: the module target, FORCE_TASK_MAP and FORCE_PMT_DVSEC set to it.
# package: the install-test target, then the packages target of the same
# build, copied to $RUNNER_TEMP/resctrl-build-packages/<label>; no job uploads it.
# The checkout needs its full history and tags for the package version.
# ROW_<label>_IMAGE and ROW_<label>_VERSION set BASE_IMAGE and KVER.
# A failed build is retried once from scratch after a minute, with a warning;
# not the package export, which a retry could serve from an untested rebuild.
# A build record whose kernfs did not come from the kernel's own source package
# (KERNFS_SOURCE) fails the row.
# Each failed attempt prints its failed step. When an attempt failed, the
# BuildKit logs go to $RUNNER_TEMP/resctrl-build-logs for upload.
set -euo pipefail

[[ $# == 2 && $2 =~ ^([01]|package)$ ]] ||
	{ echo 'Expected OS row and fallback flag (0 or 1) or package' >&2; exit 2; }
label=$1 fallback=$2 target=module
if [[ $fallback == package ]]; then
	fallback=0 target=packages
fi
root=$(cd "$(dirname "$0")/../.." && pwd)
rows=() known=0
# shellcheck source=/dev/null
. "$root/packaging/targets.sh"
for row in "${rows[@]}"; do [[ ${row%%|*} != "$label" ]] || known=1; done
(( known )) || { echo 'Unknown OS matrix row' >&2; exit 2; }
builder=resctrl-build-ci
: "${RUNNER_TEMP:?Set RUNNER_TEMP on the runner}"
[[ -z $(git -C "$root" status --porcelain) ]] || { echo 'Build a clean committed checkout' >&2; exit 1; }
docker info >/dev/null 2>&1 || { echo 'Runner needs preconfigured Docker access (no sudo fallback)' >&2; exit 1; }
docker buildx version >/dev/null 2>&1 || { echo 'Runner needs the Docker buildx plugin' >&2; exit 1; }
commit=$(git -C "$root" rev-parse HEAD)
args=(--build-arg "BUILD_JOBS=${BUILD_JOBS:-4}")
pin_image=ROW_${label}_IMAGE pin_kver=ROW_${label}_VERSION
[[ -z ${!pin_image:-} ]] || args+=(--build-arg "BASE_IMAGE=${!pin_image}")
[[ -z ${!pin_kver:-} ]] || args+=(--build-arg "KVER=${!pin_kver}")
if [[ $target == packages ]]; then
	packages=$RUNNER_TEMP/resctrl-build-packages/$label
	[[ ! -e $packages ]] || { echo 'Package output already exists' >&2; exit 1; }
	# The snapshot below is shallow: describe the commit from this checkout.
	version=$(bash "$root/packaging/version.sh" "$root")
	epoch=$(git -C "$root" show -s --format=%ct HEAD)
	args+=(--build-arg "RESCTRL_BUILD_VERSION=$version" --build-arg "SOURCE_DATE_EPOCH=$epoch"
		--build-arg "MAINTAINER=${MAINTAINER:-$(sed -n 1p "$root/AUTHORS")}")
else
	args+=(--build-arg "FORCE_TASK_MAP=$fallback" --build-arg "FORCE_PMT_DVSEC=$fallback")
fi
# The builder's BuildKit pulls the images itself, through the proxy given when
# it is created. buildx reads driver options as CSV.
driver=()
for v in http_proxy https_proxy no_proxy HTTP_PROXY HTTPS_PROXY NO_PROXY; do
	[[ -n ${!v:-} ]] || continue
	driver+=(--driver-opt "\"env.$v=${!v//\"/\"\"}\"")
	args+=(--build-arg "$v")
done
work=$(mktemp -d "$RUNNER_TEMP/resctrl-os-ci.XXXXXXXX")
ready=0 passed=0 retried=0

cleanup() {
	local rc=$? logs=$RUNNER_TEMP/resctrl-build-logs
	trap - EXIT
	set +e
	# Never a global prune: only this CI's builder, bounded to a day of builds.
	if (( ready )) && ! docker buildx prune --builder "$builder" --force --filter until=24h >/dev/null; then
		echo "Could not prune the $builder builder" >&2
		rc=1
	fi
	if (( rc || retried )) && compgen -G "$work/logs/*.log" >/dev/null; then
		mkdir -p -- "$logs" && cp -- "$work"/logs/*.log "$logs/" &&
			echo "Build logs for upload: \$RUNNER_TEMP/${logs##*/}"
	fi
	rm -rf -- "$work" || rc=1
	if (( rc == 0 && passed )); then
		if [[ $target == packages ]]; then
			echo 'PASS: distribution packages built and install-tested (no hardware qualification)'
		else
			echo 'PASS: distribution module build only (no hardware qualification)'
		fi
	fi
	exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP

# The row's Dockerfile as users build it: <target> <options>.
build() {
	docker buildx build --builder "$builder" --progress=plain \
		-f "$work/src/docker/$label/Dockerfile" --target "$@" "${args[@]}" "$work/src" \
		> "$work/logs/$1.log" 2>&1
}

# The failed step of a BuildKit log, all its output, and the error.
failed_step() {
	local log=$1 step
	step=$(sed -nE 's/^#([0-9]+) ERROR: .*/\1/p' "$log" | tail -n 1)
	if [[ -n $step ]]; then
		grep "^#$step " "$log"
		grep '^ERROR: ' "$log" | tail -n 1 || true
	else
		tail -n 20 "$log"
	fi
}

# Network hiccups are the usual cause of a failed build: once more, from scratch.
retry() {
	local name=$1 n
	for n in 1 2; do
		build "$@" && return 0
		retried=1
		echo "The $label $name build failed (attempt $n of 2):"
		failed_step "$work/logs/$name.log"
		mv -- "$work/logs/$name.log" "$work/logs/$name.attempt$n.log"
		(( n < 2 )) || return 1
		echo "::warning title=Build retried::$label $name: attempt 1 failed (output above); retrying"
		rm -rf -- "$work/out"
		sleep 60
	done
}

# A private committed snapshot: never build the developer checkout.
git init -q "$work/src"
git -C "$work/src" -c core.hooksPath=/dev/null fetch -q --depth=1 "$root" "$commit"
git -C "$work/src" -c core.hooksPath=/dev/null checkout -q --detach FETCH_HEAD
mkdir "$work/logs"
printf 'Module commit: %s\nOS row: %s; forced fallbacks: %s\n' "$commit" "$label" "$fallback"
if ! docker buildx inspect "$builder" >/dev/null 2>&1; then
	# Unless another job has just created it.
	docker buildx create --name "$builder" --driver docker-container "${driver[@]}" >/dev/null ||
		docker buildx inspect "$builder" >/dev/null
fi
ready=1
# --no-cache: the newest kernel and distribution packages, and a real install test.
if [[ $target == packages ]]; then
	retry install-test --no-cache --output type=cacheonly
	build packages --output "type=local,dest=$work/out"
	# Export only what passed the install test: the packages of that build.
	step=$(sed -nE 's,^#([0-9]+) \[build [0-9]+/[0-9]+\] RUN .*,\1,p;T;q' "$work/logs/packages.log")
	if [[ -z $step ]] || ! grep -qx "#$step CACHED" "$work/logs/packages.log"; then
		echo 'The packages target rebuilt the packages after the install test' >&2
		exit 1
	fi
else
	retry module --no-cache --output "type=local,dest=$work/out"
fi
info=$work/out/buildinfo-$label.env
expect=("LABEL=$label" BUILD=ok)
[[ $target == packages ]] || expect+=("FORCE_TASK_MAP=$fallback" "FORCE_PMT_DVSEC=$fallback")
for line in "${expect[@]}"; do
	grep -qx -- "$line" "$info" || { echo "The build record of $label lacks $line" >&2; exit 1; }
done
# Every row's kernfs comes from its kernel's own source package, never from a
# Linux revision (KERNFS_REV) or an unrecorded directory.
# shellcheck source=/dev/null
kernfs=$(. "$info" && echo "${KERNFS:-} (${KERNFS_SOURCE:-none})")
case $kernfs in
*'(none)' | *'(unknown)' | *'(git '*)
	echo "The $label build took kernfs $kernfs, not from its kernel's source package" >&2
	exit 1
	;;
esac
# shellcheck source=/dev/null
(. "$info" && printf 'Kernel: %s (%s); AET: %s; kernfs: %s\n' "$KVER" "$IMAGE" "$AET" "$KERNFS_SOURCE")
if [[ $target == packages ]]; then
	mkdir -p "$packages"
	cp -- "$work/out"/* "$packages/"
	(cd "$packages" && sha256sum -- *)
else
	# shellcheck source=/dev/null
	module=$(. "$info" && echo "$RESCTRL_MODNAME").ko
	[[ -s $work/out/$module ]]
	(cd "$work/out" && sha256sum -- "$module")
fi
passed=1