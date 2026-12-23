#!/usr/bin/env bash
set -euo pipefail
# Some jobs run a Python that has no installed package.
export PYTHONPATH="$PWD/src"
exec python3 -I -S -B "$(dirname -- "${BASH_SOURCE[0]}")/runner/ci_job.py" "$@"
