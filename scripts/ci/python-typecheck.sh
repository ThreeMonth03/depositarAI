#!/usr/bin/env bash
set -euo pipefail

python3 -I -S -B scripts/ci/typecheck-baseline.py \
  --base="${PROGRAMS_BASE:-${BASE_SHA:-origin/main}}"

baseline=.basedpyright/baseline.json
temporary_baseline=$(mktemp)
trap 'rm -f "$temporary_baseline"' EXIT
cp "$baseline" "$temporary_baseline"

# Use one worker so diagnostic inference stays consistent across runs.
python3 -I -B -m basedpyright --pythonpath "$(command -v python3)" --threads 1 \
  --baselinemode=auto --baselinefile "$temporary_baseline"
if ! cmp -s "$baseline" "$temporary_baseline"; then
  diff -u --label "$baseline" --label "$baseline" \
    "$baseline" "$temporary_baseline" >&2 || true
  echo 'Type errors were fixed. Regenerate and commit the smaller baseline.' >&2
  exit 1
fi
