#!/usr/bin/env bash
# Check the types of the Python code with basedpyright.
set -euo pipefail

if [[ -e .basedpyright/baseline.json ]] || grep -q baselineFile pyproject.toml; then
  echo 'Fix the type errors instead of recording them in a baseline.' >&2
  exit 1
fi
python=$(command -v python3)
# Use one worker so diagnostic inference stays consistent across runs.
python3 -I -B -m basedpyright --pythonpath "$python" --threads 1
