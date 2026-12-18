#!/usr/bin/env bash
set -euo pipefail
exec python3 -I -S -B "$(dirname -- "${BASH_SOURCE[0]}")/ci_job.py" "$@"
