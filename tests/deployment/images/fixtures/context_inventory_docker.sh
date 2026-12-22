#!/usr/bin/env bash
set -euo pipefail
[[ $1 == buildx && $2 == bake ]]
while [[ $1 != --set ]]; do shift; done
[[ $# == 3 && $3 == *-context && $2 == "$3.output=type=local,dest="* ]]
output=${2#*=type=local,dest=}
mkdir -p "$output"
cp -R "${CONTEXT_FIXTURE:?}" "$output/ctx"
