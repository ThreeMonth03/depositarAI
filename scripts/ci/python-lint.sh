#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$project_dir"
export PYTHONDONTWRITEBYTECODE=1

action=${1:-check}
if [[ $# -gt 1 || ! "$action" =~ ^(install|install-ci|check|format|fix)$ ]]; then
  echo 'Usage: python-lint.sh [install|install-ci|check|format|fix]' >&2
  exit 2
fi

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
  tool_policy versions
  exit
fi

tool_policy versions
# Load the policy explicitly so Ruff keeps its pre-packaging target defaults.
ruff_options=(--config ruff.toml --no-cache)
lint_roots=(search scripts tests deploy)
if [[ "$action" == fix || "$action" == format ]]; then
  recipe_paths=$(python3 -I -S -B scripts/ci/catalog_summary.py --paths)
  write_options=("${ruff_options[@]}" --config "extend-exclude = $recipe_paths")
  if [[ "$action" == fix ]]; then
    python3 -I -B -m ruff check "${write_options[@]}" \
      --fix-only --no-unsafe-fixes "${lint_roots[@]}"
  fi
  python3 -I -B -m ruff format "${write_options[@]}" "${lint_roots[@]}"
  if [[ "$action" == fix ]]; then
    python3 -I -B -m ruff check "${ruff_options[@]}" "${lint_roots[@]}"
  fi
  exit
fi

python3 -I -B -m ruff check "${ruff_options[@]}" "${lint_roots[@]}"
python3 -I -B -m ruff format --check "${ruff_options[@]}" "${lint_roots[@]}"
bash scripts/ci/python-unused.sh
