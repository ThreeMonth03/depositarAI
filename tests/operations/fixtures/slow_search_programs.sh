#!/usr/bin/env bash
# Stand in for the site and its cluster while a test runs the guide's commands.
# The test sets the variables.
set -euo pipefail

python3() {
  if [[ $2 == site ]]; then
    printf '{"slot":"%s"}' "${slot:?}"
  elif [[ $2 == request && ${4:-} == --namespace ]]; then
    [[ $3 == "${request_id:?}" && $5 == "${SITE_NAMESPACE:?}" &&
      $6 == --since-time && $7 == "${from_utc:?}" ]] || return 1
    printf '{"events":[{"source":"bff","event":"turn"},'
    printf '{"source":"api","event":"turn","timing_ms":{"queue":1},'
    printf '"model_calls":{"planner":{"attempts":2}}}]}\n'
  else
    "${python:?}" "$@"
  fi
}

kubectl() {
  [[ $4 == "deployment/${api:?}" ]] || return 1
  printf '{"request_id":"%s","event":"turn",' "${request_id:?}"
  printf '"timing_ms":{"queue":1},"model_calls":{"planner":{"attempts":2}}}\n'
}
