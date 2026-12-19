#!/usr/bin/env bash
# Feed reviewdog optional ShellCheck diagnostics for changed shell sources.
set -euo pipefail
base=$1

check_files() {
  local path first_line status=0
  local -a files=()
  local shebang='^#![[:blank:]]*/[^[:blank:]]*/(env[[:blank:]]+(-S[[:blank:]]+)?)?(bash|dash|ksh|sh)([[:blank:]]|$)'
  while IFS= read -r -d '' path; do
    [[ -f "$path" && ! -L "$path" ]] || continue
    case "$path" in
      *.sh|*.bash|*.dash|*.ksh) files+=("$path") ;;
      *)
        if IFS= read -r -n 128 first_line < "$path" &&
          [[ "$first_line" =~ $shebang ]]; then
          files+=("$path")
        fi
        ;;
    esac
  done
  if (( ${#files[@]} == 0 )); then
    # reviewdog rejects empty input, so report an empty checkstyle document.
    printf '%s\n' '<?xml version="1.0" encoding="UTF-8"?>' '<checkstyle version="4.3"></checkstyle>'
    return 0
  fi

  shellcheck --norc --external-sources --source-path=SCRIPTDIR --source-path=. \
    --enable=check-unassigned-uppercase,avoid-nullary-conditions,check-set-e-suppressed,check-extra-masked-returns \
    --include=SC2154,SC2244,SC2310,SC2311,SC2312 --format=checkstyle \
    -- "${files[@]}" || status=$?
  # Exit 1 carries findings for reviewdog. Preserve execution errors.
  if (( status > 1 )); then
    return "$status"
  fi
}

git diff --no-ext-diff --name-only --diff-filter=ACMRT -z "$base" HEAD -- |
  check_files |
  reviewdog -f=checkstyle -filter-mode=added -fail-level=any \
    -diff="git diff --no-ext-diff --no-color $base HEAD --"
