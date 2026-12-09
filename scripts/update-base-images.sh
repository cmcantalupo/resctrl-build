#!/bin/bash
# SPDX-License-Identifier: GPL-2.0
# Usage: update-base-images.sh [<label>...]
# Pins the base image of each row (default: all) to the multi-platform index
# digest that its registry serves for the row's tag now, as
# <image>:<tag>@sha256:<digest>, in packaging/targets.sh and in the row's
# docker/<label>/Dockerfile. Review and test the diff before committing it; a
# new digest is new, unreviewed input.
# Needs Docker with buildx and access to the registries.
set -euo pipefail

here=$(cd "$(dirname "$0")/.." && pwd)
rows=()
# shellcheck source=packaging/targets.sh
. "$here/packaging/targets.sh"

want=("$@")
for label in "${want[@]}"; do
        found=0
        for row in "${rows[@]}"; do
                [[ ${row%%|*} != "$label" ]] || found=1
        done
        (( found )) || { echo "unknown row: $label" >&2; exit 2; }
done

for row in "${rows[@]}"; do
        IFS='|' read -r label image _ <<<"$row"
        if (( ${#want[@]} )); then
                [[ " ${want[*]} " == *" $label "* ]] || continue
        fi
        tag=${image%%@*}
        info=$(docker buildx imagetools inspect "$tag")
        digest=$(awk '$1 == "Digest:" { print $2; exit }' <<<"$info")
        [[ $digest =~ ^sha256:[0-9a-f]{64}$ ]] ||
                { echo "$label: no index digest for $tag" >&2; exit 1; }
        pinned=$tag@$digest
        sed -i "s#^\\([[:space:]]*\"$label|\\)[^|]*#\\1$pinned#" "$here/packaging/targets.sh"
        sed -i -e "s#^ARG BASE_IMAGE=.*#ARG BASE_IMAGE=$pinned#" \
                -e "s#^\\(\\#   BASE_IMAGE  *default \\).*#\\1$pinned#" \
                "$here/docker/$label/Dockerfile"
        echo "$label $pinned"
done
