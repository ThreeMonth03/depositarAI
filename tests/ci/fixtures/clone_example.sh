#!/usr/bin/env bash
set -euo pipefail
read_lines() {
    local input="$1" result="$2"
    local line prefix='fixture:'
    while IFS= read -r line; do
        if [[ "$line" == "$prefix"* && -n "${line#"$prefix"}" ]]; then
            printf '%s\n' "${line#"$prefix"}" >> "$result"
        else
            printf 'ignored %s\n' "$line" >&2
        fi
    done < "$input"
    sort -u "$result"
}
read_lines "$@"
