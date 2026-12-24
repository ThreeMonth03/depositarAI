#!/usr/bin/env bash
# Run one check of scripts/ci/jobs.toml, for example: bash scripts/ci/ci.sh lint
set -euo pipefail
# Some jobs run a Python that has no installed package.
export PYTHONPATH="$PWD/src"
exec python3 -S -B -m scripts.ci.runner.ci_job "$@"
