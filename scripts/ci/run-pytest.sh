#!/usr/bin/env bash

pytest_selection() {
  local image='image and not (dedicated or api_checkout)'
  local common='web_common and not web_trace'
  local suite=${1#--} marks
  # The API test image omits Redis, which this module imports at collection.
  local api=(--ignore=search/tests/test_shared_sessions.py)
  case "$1" in
    --core-unit) pytest_args=(tests -m unit) ;;
    --geo-maintenance) pytest_args=(tests/unit/catalog -m geo_maintenance) ;;
    --host-contracts)
      pytest_args=(
        tests/test_search_ci_scope.py tests/unit/deployment/candidate/test_policy.py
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
        tests/integration/public_entry/test_abuse_control.py tests/integration/test_model_volume.py
        tests/unit/deployment/gateway/test_activation.py tests/unit/deployment/public_entry
        tests/unit/operations/test_bounded_http.py -m "$marks"
      )
      ;;
    --search-image) pytest_args=(search/tests "${api[@]}" -m "$image") ;;
    --api-checkout)
      pytest_args=(
        tests/unit/deployment/k3s/test_refresh.py
        tests/unit/deployment/k3s/test_shadow_fixture.py
        tests/unit/deployment/k3s/test_tls.py
        tests/unit/deployment/test_python_unused_gate.py
        "${api[@]}" -m api_checkout
      )
      ;;
    --web-contract) pytest_args=(tests/test_search_web_deploy.py -m web_contract) ;;
    --web-common) pytest_args=(search/tests "${api[@]}" -m "$common") ;;
    --search-and-web) pytest_args=(search/tests "${api[@]}" -m "($image) or ($common)") ;;
    --web-trace) pytest_args=(tests/unit/trace "${api[@]}" -m web_trace) ;;
    --session-schema) pytest_args=(search/tests/test_shared_sessions.py -m session_schema) ;;
    --duplication) pytest_args=(tests/unit/ci/test_duplication.py -m duplication) ;;
    --web-intranet) pytest_args=(tests/integration/test_intranet_web_runtime.py -m web_intranet) ;;
    --web-bootstrap) pytest_args=(tests/unit/deployment/gateway/test_activation.py -m web_bootstrap) ;;
    --web-public-entry)
      pytest_args=(
        tests/integration/public_entry tests/integration/test_gpu_local_volume.py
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
