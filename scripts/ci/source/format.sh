#!/usr/bin/env bash
# Format the tracked Python files and shell scripts.
set -euo pipefail

bash scripts/ci/source/python-lint.sh format
git ls-files -z -- '*.sh' '*.bash' | xargs -0 -r shfmt --write --
