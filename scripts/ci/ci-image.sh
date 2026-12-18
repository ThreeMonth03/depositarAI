#!/usr/bin/env bash
set -euo pipefail
if [[ ${1:-} == graph ]]; then
  shift
  exec python3 -B "$(dirname -- "${BASH_SOURCE[0]}")/ci_image_graph.py" "$@"
fi
exec python3 -B "$(dirname -- "${BASH_SOURCE[0]}")/ci_image.py" "$@"
