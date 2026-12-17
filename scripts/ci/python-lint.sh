#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$project_dir"
export PYTHONDONTWRITEBYTECODE=1

action=${1:-check}
if [[ $# -gt 1 || ! "$action" =~ ^(install|install-ci|check|format)$ ]]; then
  echo 'Usage: python-lint.sh [install|install-ci|check|format]' >&2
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
  requirements_file=$(mktemp)
  trap 'rm -f "$requirements_file"' EXIT
  groups=()
  if [[ "$action" == install-ci ]]; then
    groups+=(--only-group lint-ci)
  fi
  tool_policy "$action" "${groups[@]}" > "$requirements_file"
  python3 -I -B -m pip install --disable-pip-version-check --no-deps \
    --require-hashes --only-binary=:all: -r "$requirements_file"
  if [[ "$action" == install-ci ]]; then
    python3 -I -B -m pip check
  fi
  tool_policy versions
  exit
fi

tool_policy versions
# Load the policy explicitly so Ruff keeps its pre-packaging target defaults.
ruff_options=(--config ruff.toml --no-cache)
lint_roots=(search scripts tests deploy/docker)
if [[ "$action" == format ]]; then
  recipe_paths=$(python3 -I -S -B scripts/ci/catalog-summary.py --paths)
  python3 -I -B -m ruff format "${ruff_options[@]}" \
    --config "extend-exclude = $recipe_paths" "${lint_roots[@]}"
  exit
fi

python3 -I -B -m ruff check "${ruff_options[@]}" "${lint_roots[@]}"
python3 -I -B -m ruff format --check "${ruff_options[@]}" "${lint_roots[@]}"
bash scripts/ci/python-unused.sh
