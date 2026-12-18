#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$project_dir"
export PYTHONDONTWRITEBYTECODE=1

usage() {
  echo 'Usage: python-lint.sh [install|install-ci|check|format|fix]' >&2
  echo '       python-lint.sh {ruff-check|ruff-format} FILE...' >&2
  exit 2
}

action=${1:-check}
if (( $# )); then
  shift
fi
case "$action" in
  install|install-ci|check|format|fix) (( $# == 0 )) || usage ;;
  ruff-check|ruff-format) (( $# > 0 )) || usage ;;
  *) usage ;;
esac

run_ruff() {
  local command=$1
  shift
  # Load the policy explicitly so Ruff keeps its pre-packaging target defaults.
  "$ruff_bin" "$command" --config ruff.toml --no-cache "$@"
}

tool_policy() {
  local mode=$1
  shift
  uv export --project dependencies --frozen --no-python-downloads \
    --only-group lint "$@" |
    python3 -I -B scripts/ci/lint_tool_policy.py "$mode"
}

if [[ "$action" == install* ]]; then
  groups=()
  profile=lint
  if [[ "$action" == install-ci ]]; then
    profile=lint-ci
    groups+=(--only-group lint-ci)
  fi
  tool_policy "$action" "${groups[@]}" > /dev/null
  prefix=$(python3 -I -B -c 'import sys; print(sys.prefix)')
  bash scripts/ci/install-python-profile.sh \
    --profile "$profile" --python "$(command -v python3)" --prefix "$prefix"
  if [[ "$action" == install-ci ]]; then
    python3 -I -B -m pip check
  fi
  tool_policy versions > /dev/null
  exit
fi

ruff_bin=$(tool_policy versions)
lint_paths=(search scripts tests deploy)
if [[ "$action" == ruff-* ]]; then
  lint_paths=(--force-exclude -- "$@")
fi
if [[ "$action" == fix || "$action" == format ]]; then
  recipe_paths=$(python3 -I -S -B scripts/ci/catalog_summary.py --paths)
  write_options=(--config "extend-exclude = $recipe_paths")
  if [[ "$action" == fix ]]; then
    run_ruff check "${write_options[@]}" \
      --fix-only --no-unsafe-fixes "${lint_paths[@]}"
  fi
  run_ruff format "${write_options[@]}" "${lint_paths[@]}"
  if [[ "$action" == fix ]]; then
    run_ruff check "${lint_paths[@]}"
  fi
  exit
fi

if [[ "$action" != ruff-format ]]; then
  run_ruff check "${lint_paths[@]}"
fi
if [[ "$action" != ruff-check ]]; then
  run_ruff format --check "${lint_paths[@]}"
fi
if [[ "$action" == check ]]; then
  bash scripts/ci/python-unused.sh
fi
