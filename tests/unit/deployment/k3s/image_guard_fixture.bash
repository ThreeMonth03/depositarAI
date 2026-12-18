#!/usr/bin/env bash
# Stub the Python image-store guard when exercising the runbook commands.
K3S_IMAGE_STORE='fixture image store'

python3() {
  local usage=${image_usage:-79}
  [[ $1 == -I && $2 == -B && $3 == */image-filesystem.py &&
     $4 == guard && $5 == "$K3S_IMAGE_STORE" ]] || return 2
  printf 'Measured %s%%\n' "$usage"
  (( usage < 80 )) || return 1
  shift 5
  "$@"
}
