#!/usr/bin/env bash
# Stub the Python image-store guard when exercising the runbook commands.
K3S_IMAGE_STORE='fixture image store'
export KUBECONFIG=fixture-kubeconfig
REFRESH_PYTHON=/fixture/python
REFRESH_CONFIG=/fixture/refresh.json

python3() {
  if [[ $* == *search.operations.deployment.k3s_preflight* ]]; then
    if [[ $4 == --active-refresh-slot && $5 == fixture-refresh-root ]]; then
      printf '%s\n' '{"slot":"0123456789abcdef"}'
      return 0
    fi
    [[ $4 == --release-tls && -s $5 ]] || return 2
    if [[ ${10:-} == --refresh-root ]]; then
      [[ ${11:-} == fixture-refresh-root ]] || return 2
      return "${slot_refusal:-0}"
    fi
    return "${tls_refusal:-0}"
  fi
  if [[ $3 == search.operations.deployment.k3s_release ]]; then
    if [[ $4 == --check-refresh-units ]]; then
      [[ $5 == "$REFRESH_PYTHON" && $6 == "$REFRESH_CONFIG" ]]
      return
    fi
    local expected_root=''
    [[ ${!#} != cutover.refreshSlot=0123456789abcdef ]] ||
      expected_root=fixture-refresh-root
    [[ $6 == "$expected_root" && -s $7 ]] || return 2
    local release=$4 namespace=$5
    shift 7
    helm upgrade --install "$release" deploy/k3s/chart --namespace "$namespace" "$@"
    return
  fi
  local usage=${image_usage:-79}
  [[ $1 == -I && $2 == -B && $3 == */image-filesystem.py &&
     $4 == guard && $5 == "$K3S_IMAGE_STORE" ]] || return 2
  printf 'Measured %s%%\n' "$usage"
  (( usage < 80 )) || return 1
  shift 5
  "$@"
}

k3s_release_conditional_probe() {
  local tls_refusal=1
  if k3s_release fixture fixture ""; then
    return 1
  fi
}
