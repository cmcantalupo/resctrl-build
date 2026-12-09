#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
# ShellCheck at every severity on each tracked shell script: a *.sh file, or a
# file whose first line names sh or bash. The repository's .shellcheckrc applies.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

shebang='^#![[:space:]]*(/usr/bin/env[[:space:]]+)?[^[:space:]]*(ba)?sh([[:space:]]|$)'
files=()
while IFS= read -r -d '' file; do
	[[ -f $file && ! -L $file ]] || continue
	if [[ $file == *.sh ]] || head -n 1 -- "$file" | grep -aEq "$shebang"; then
		files+=("$file")
	fi
done < <(git ls-files -z)

((${#files[@]})) || { echo 'No shell scripts found' >&2; exit 1; }
printf 'ShellCheck on %d scripts\n' "${#files[@]}"
shellcheck -- "${files[@]}"
