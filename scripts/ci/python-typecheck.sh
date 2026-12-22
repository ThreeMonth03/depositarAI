#!/usr/bin/env bash
set -euo pipefail

python=$(command -v python3)
# Use one worker so diagnostic inference stays consistent across runs.
python3 -I -B -m basedpyright --pythonpath "$python" --threads 1
