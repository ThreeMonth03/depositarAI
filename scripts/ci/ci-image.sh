#!/usr/bin/env bash
set -euo pipefail
if [[ ${1:-} == dev ]]; then
  shift
  runner_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
  PYTHONPATH="$runner_root" exec python3 -B "$runner_root/scripts/ci/ci_image_dev.py" "$@"
fi
if [[ ${1:-} == graph ]]; then
  shift
  exec python3 -B "$(dirname -- "${BASH_SOURCE[0]}")/ci_image_graph.py" "$@"
fi
exec python3 -B "$(dirname -- "${BASH_SOURCE[0]}")/ci_image.py" "$@"
