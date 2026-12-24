#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
cd "$project_dir"
export PYTHONDONTWRITEBYTECODE=1

usage() {
  echo 'Usage: python-lint.sh [check|format|fix]' >&2
  echo '       python-lint.sh {ruff-check|ruff-format} FILE...' >&2
  exit 2
}

action=${1:-check}
if (($#)); then
  shift
fi
case "$action" in
  check | format | fix) (($# == 0)) || usage ;;
  ruff-check | ruff-format) (($# > 0)) || usage ;;
  *) usage ;;
esac

run_ruff() {
  local command=$1
  shift
  # Load the policy explicitly so Ruff keeps its pre-packaging target defaults.
  "$ruff_bin" "$command" --config ruff.toml --no-cache "$@"
}

ruff_bin=$(
  uv export --project dependencies --frozen --no-python-downloads \
    --only-group lint |
    python3 -I -B scripts/ci/source/lint_tool_policy.py
)
lint_paths=(conftest.py src scripts tests deploy)
if [[ "$action" == ruff-* ]]; then
  lint_paths=(--force-exclude -- "$@")
fi
if [[ "$action" == fix || "$action" == format ]]; then
  if [[ "$action" == fix ]]; then
    run_ruff check --fix-only --no-unsafe-fixes "${lint_paths[@]}"
  fi
  run_ruff format "${lint_paths[@]}"
  if [[ "$action" == fix ]]; then
    run_ruff check "${lint_paths[@]}"
  fi
  exit
fi

if [[ "$action" != ruff-format ]]; then
  run_ruff check "${lint_paths[@]}"
  # A package file holds only its docstring, and no test has so many conditions
  # that one message can't say which value is wrong. Ruff has these rules only
  # in its preview, so they run alone and the rules above stay stable.
  run_ruff check --preview --select RUF067,PLR0916 \
    --config 'lint.ruff.strictly-empty-init-modules = true' \
    --config 'lint.pylint.max-bool-expr = 14' "${lint_paths[@]}"
fi
if [[ "$action" != ruff-check ]]; then
  run_ruff format --check "${lint_paths[@]}"
fi
if [[ "$action" == check ]]; then
  bash scripts/ci/source/python-unused.sh
fi
