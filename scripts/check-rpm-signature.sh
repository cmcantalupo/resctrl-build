#!/bin/bash
# SPDX-License-Identifier: GPL-2.0
# Usage: check-rpm-signature.sh <package.rpm>...
# Fails unless every package carries a good signature of a key that an enabled
# repository with gpgcheck=1 names in gpgkey= as a local file (the distribution's
# own keys on dnf systems). dnf download checks a package against the
# repository metadata only, so the dnf rows run this on what they download
# (docs/security.md, Distribution packages). The keys go into a temporary rpm
# database: no root is needed, and the system's own is left alone.
# $releasever, $releasever_major and $basearch in a key's path are taken from
# /etc/os-release and uname. RESCTRL_BUILD_SYSROOT stands in for / where the
# repository files and keys are read (tests).
set -euo pipefail

prog=${0##*/}

die() {
	printf '%s: %s\n' "$prog" "$1" >&2
	shift
	(( $# == 0 )) || printf '  %s\n' "$@" >&2
	exit 1
}

(( $# > 0 )) || { echo "Usage: $prog <package.rpm>..." >&2; exit 2; }
command -v rpmkeys >/dev/null || die "missing command: rpmkeys"

sysroot=${RESCTRL_BUILD_SYSROOT:-}
releasever='' arch=$(uname -m)
if [[ -f $sysroot/etc/os-release ]]; then
	# shellcheck source=/dev/null
	releasever=$(. "$sysroot/etc/os-release" && echo "${VERSION_ID:-}")
fi
major=${releasever%%.*}

# The gpgkey= entries of the enabled repositories that check signatures. dnf5
# keeps its defaults under /usr/share.
repo_keys() {
	local f
	for f in "$sysroot"/etc/yum.repos.d/*.repo "$sysroot"/etc/dnf/repos.d/*.repo \
		"$sysroot"/usr/share/dnf5/repos.d/*.repo; do
		[[ -f $f ]] || continue
		awk '
		function flush(   i) {
			if (!bad && tolower(enabled) ~ /^(1|yes|true|on)$/ && tolower(check) ~ /^(1|yes|true|on)$/)
				for (i = 1; i <= n; i++) print keys[i]
			enabled = "1"; check = ""; bad = 0; last = ""; n = 0
		}
		function add(s,   parts, m, i) {
			m = split(s, parts, /[ \t,]+/)
			for (i = 1; i <= m; i++) if (parts[i] != "") keys[++n] = parts[i]
		}
		BEGIN { enabled = "1" }
		/^[ \t]*[#;]/ { next }
		/^[ \t]*$/ { last = ""; next }
		/^\[/ { flush(); next }
		# An indented line continues the previous value, as in dnf. One with
		# nothing to continue, or one that continues enabled or gpgcheck, makes the
		# section unreadable: it contributes no keys.
		/^[ \t]/ {
			if (last == "" || last == "enabled" || last == "gpgcheck") bad = 1
			else if (last == "gpgkey") add($0)
			next
		}
		/^[^=[:space:]]+[ \t]*=/ {
			key = $0; sub(/[ \t]*=.*/, "", key)
			val = $0; sub(/^[^=]*=[ \t]*/, "", val); sub(/[ \t\r]+$/, "", val)
			last = key
			if (key == "enabled") enabled = val
			else if (key == "gpgcheck") check = val
			else if (key == "gpgkey") { n = 0; add(val) }
			next
		}
		END { flush() }
		' "$f"
	done
}

keys=()
declare -A seen=()
while read -r url; do
	[[ $url == file://* ]] || continue
	path=${url#file://}
	for var in releasever_major releasever basearch; do
		case $var in
		releasever_major) value=$major ;;
		releasever) value=$releasever ;;
		basearch) value=$arch ;;
		esac
		path=${path//\$\{$var\}/$value}
		path=${path//\$$var/$value}
	done
	[[ $path == /* && $path != *'$'* && -f $sysroot$path && -z ${seen[$path]:-} ]] || continue
	seen[$path]=1
	keys+=("$sysroot$path")
done < <(repo_keys)
(( ${#keys[@]} )) ||
	die "no local gpgkey= file of an enabled repository with gpgcheck=1" \
		"(looked in $sysroot/etc/yum.repos.d, /etc/dnf/repos.d, /usr/share/dnf5/repos.d)"

tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
db=$tmp/db
for key in "${keys[@]}"; do
	rpmkeys --dbpath "$db" --import "$key" >&2 || echo "$prog: could not import $key" >&2
done

bad=0
for pkg; do
	rc=0
	out=$(LC_ALL=C rpmkeys --dbpath "$db" --checksig -- "$pkg" 2>&1) || rc=$?
	# An unsigned package passes with only "digests OK".
	if (( rc == 0 )) && [[ $out == *'digests signatures OK' ]]; then
		continue
	fi
	bad=1
	printf '%s: %s is not signed with a key of its repositories (rpmkeys: %s)\n' \
		"$prog" "${pkg##*/}" "${out:-exit $rc}" >&2
done
(( bad == 0 )) || die "refusing the packages above; the keys were:" "${keys[@]}"
echo "$prog: $# package(s) verified with ${keys[*]##*/}" >&2
