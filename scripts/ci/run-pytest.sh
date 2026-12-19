#!/usr/bin/env bash

pytest_selection() {
  local image='image and not dedicated' common=web_common
  local search=(search/tests --ignore=search/tests/test_shared_sessions.py)
  case "$1" in
    --search-image) pytest_args=("${search[@]}" -m "$image") ;;
    --api-checkout) pytest_args=(tests -m api_checkout) ;;
    --web-contract) pytest_args=(tests/test_search_web_deploy.py -m web_contract) ;;
    --web-common) pytest_args=("${search[@]}" -m "$common") ;;
    --search-and-web) pytest_args=("${search[@]}" -m "($image) or $common") ;;
    --web-trace) pytest_args=(tests/unit/trace) ;;
    *) return 1 ;;
  esac
  pytest_args=("--ci-test-suite=${1#--}" "${pytest_args[@]}")
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
  set -euo pipefail
  if pytest_selection "${1:-}"; then
    shift
    set -- "${pytest_args[@]}" "$@"
  fi

  python_cmd=(python3 -B)
  if [[ -n "${COVERAGE_FILE:-}" ]]; then
    mkdir -p -- "$(dirname -- "$COVERAGE_FILE")"
    python_cmd+=(-m coverage run --parallel-mode)
  fi
  exec "${python_cmd[@]}" -m pytest -v --durations=25 "$@"
fi
