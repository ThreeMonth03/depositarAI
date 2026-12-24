#!/usr/bin/env bash
# Write the page's generated files, or compare them with --check.
set -euo pipefail
export PYTHONPATH="$PWD/src"
python3 -B -m scripts.ci.web.export_web_schema |
  (cd web && node generate-contract.js /dev/stdin "$@")
