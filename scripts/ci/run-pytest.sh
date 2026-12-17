#!/usr/bin/env bash
set -euo pipefail

python=(python3 -B)
if [[ -n "${COVERAGE_FILE:-}" ]]; then
  python+=(-m coverage run --parallel-mode)
fi
exec "${python[@]}" -m pytest -v --durations=25 "$@"
