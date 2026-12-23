#!/usr/bin/env bash
set -euo pipefail
exec python3 -I -B "$(dirname -- "${BASH_SOURCE[0]}")/install_python_profile.py" "$@"
