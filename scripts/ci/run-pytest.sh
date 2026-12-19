#!/usr/bin/env bash
set -euo pipefail

if [[ ${1:-} == --search-image ]]; then
  shift
  set -- search/tests --ignore=search/tests/test_shared_sessions.py \
    -m 'image and not dedicated' "$@"
fi

python=(python3 -B)
if [[ -n "${COVERAGE_FILE:-}" ]]; then
  python+=(-m coverage run --parallel-mode)
fi
exec "${python[@]}" -m pytest -v --durations=25 "$@"
