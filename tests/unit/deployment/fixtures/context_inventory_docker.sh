#!/usr/bin/env bash
set -euo pipefail

while [[ $1 != --target ]]; do shift; done
[[ $2 == context-inventory ]]
shift 2
[[ $1 == --output && $2 == type=local,dest=* ]]
output=${2#type=local,dest=}
mkdir -p "$output"
cp -R "${CONTEXT_FIXTURE:?}" "$output/ctx"
