#!/usr/bin/env bash
# Stand in for the site and its cluster while a test runs the guide's commands.
# The test sets the variables.
set -euo pipefail

python3() {
  if [[ $2 == site ]]; then
    printf '{"slot":"%s"}' "${slot:?}"
  else
    "${python:?}" "$@"
  fi
}

kubectl() {
  [[ $4 == "deployment/${api:?}" ]] || return 1
  printf '{"request_id":"%s","event":"turn",' "${request_id:?}"
  printf '"timing_ms":{"queue":1},"model_calls":{"planner":{"attempts":2}}}\n'
}
