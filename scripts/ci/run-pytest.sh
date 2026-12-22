#!/usr/bin/env bash

pytest_selection() {
  local image='image and not (dedicated or api_checkout)'
  local common='web_common and not web_trace'
  local suite=${1#--} marks
  # Collect only modules whose dependencies are installed in the API image.
  # Keep this list aligned with missed_lanes and the API collection test.
  # Redis session tests and host-only contracts have their own selectors.
  local api=(
    tests/api tests/http tests/planning tests/reranker tests/transport
    tests/test_eligibility.py tests/test_scope.py tests/test_secrets.py tests/test_serialization.py
    tests/website_backend/test_public_projection.py tests/website_backend/test_website.py
    tests/website_backend/test_website_identity.py tests/website_backend/test_website_overview.py
    tests/website_backend/test_website_trace.py
  )
  case "$1" in
    --core-unit) pytest_args=(tests -m unit) ;;
    --geo-maintenance) pytest_args=(tests/catalog -m geo_maintenance) ;;
    --host-contracts)
      pytest_args=(
        tests/ci/test_ci_scope.py tests/deployment/candidate/test_policy.py
        -m host_contracts
      )
      ;;
    --host-runtime)
      suite=${2:-host-runtime}
      case "$suite" in
        runtime-offline) marks='host_runtime and not docker_daemon' ;;
        runtime-docker) marks='host_runtime and docker_daemon' ;;
        *) marks=host_runtime ;;
      esac
      pytest_args=(
        tests/integration/public_entry/test_abuse_control.py tests/operations/models/test_model_volume_runtime.py
        tests/deployment/gateway/test_activation.py tests/deployment/public_entry
        tests/operations/shared/test_bounded_http.py -m "$marks"
      )
      ;;
    --search-image) pytest_args=("${api[@]}" -m "$image") ;;
    --api-checkout)
      pytest_args=(
        tests/deployment/k3s/test_refresh.py
        tests/deployment/k3s/test_shadow_fixture.py
        tests/deployment/k3s/test_tls.py
        tests/ci/test_python_unused_gate.py
        -m api_checkout
      )
      ;;
    --web-contract) pytest_args=(tests/website_backend/test_website_deploy.py -m web_contract) ;;
    --web-common) pytest_args=("${api[@]}" -m "$common") ;;
    --search-and-web) pytest_args=("${api[@]}" -m "($image) or ($common)") ;;
    --web-trace) pytest_args=(tests/trace -m web_trace) ;;
    --session-schema) pytest_args=(tests/website_backend/test_shared_sessions.py -m session_schema) ;;
    --duplication) pytest_args=(tests/ci/test_duplication.py -m duplication) ;;
    --web-intranet) pytest_args=(tests/website_backend/test_intranet_web_runtime.py -m web_intranet) ;;
    --web-bootstrap) pytest_args=(tests/deployment/gateway/test_activation.py -m web_bootstrap) ;;
    --web-public-entry)
      pytest_args=(
        tests/integration/public_entry
        -m "${2:-oss_policy_anubis or oss_policy_runtime or oss_gateway_a or oss_gateway_b}"
      )
      ;;
    *) return 1 ;;
  esac
  pytest_args=("--ci-test-suite=$suite" "${pytest_args[@]}")
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
  set -euo pipefail
  if [[ ${1:-} == --describe-selections ]]; then
    shift
    for lane; do
      pytest_selection "--$lane"
      printf '%s\t' "$lane" "${pytest_args[@]}"
      printf '\n'
    done
    exit 0
  fi
  if pytest_selection "${1:-}"; then
    selection=$1
    shift
    set -- "${pytest_args[@]}" "$@"
    if [[ ${PYTEST_WORKERS:-} == 2 && -n ${CI_WORKER_BUDGET:-} ]]; then
      case "$selection" in
        --core-unit|--search-and-web) set -- "$@" -n 2 --dist loadgroup ;;
      esac
    fi
  fi

  if [[ -n ${CI_WORKER_BUDGET:-} ]]; then
    set -- "$@" --ci-worker-budget="$CI_WORKER_BUDGET"
    unset CI_WORKER_BUDGET PYTEST_WORKERS
  fi
  python_cmd=(python3 -B)
  if [[ -n "${COVERAGE_FILE:-}" ]]; then
    mkdir -p -- "$(dirname -- "$COVERAGE_FILE")"
    python_cmd+=(-m coverage run --parallel-mode)
  fi
  exec "${python_cmd[@]}" -m pytest -v --durations=25 "$@"
fi
