#!/usr/bin/env bash
set -euo pipefail
# Some jobs run a Python that has no installed package.
export PYTHONPATH="$PWD/src"
exec python3 -S -B -m scripts.ci.runner.ci_job "$@"
