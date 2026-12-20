#!/usr/bin/env bash
set -euo pipefail

ci_dir=$(dirname -- "${BASH_SOURCE[0]}")
prefix=${1:?Usage: docs-env.sh PREFIX}
python3 -m venv "$prefix"
bash "$ci_dir/install-uv.sh" "$prefix/bin"
PATH="$prefix/bin:$PATH" bash "$ci_dir/install-python-profile.sh" \
  --profile docs --python "$prefix/bin/python" --prefix "$prefix"
