#!/usr/bin/env bash
# Format the tracked Python files and shell scripts.
set -euo pipefail

git ls-files -z -- '*.py' | xargs -0 -r ruff format --
git ls-files -z -- '*.sh' '*.bash' | xargs -0 -r shfmt --write --
