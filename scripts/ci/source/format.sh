#!/usr/bin/env bash
# Format the Python files and shell scripts, also those that Git doesn't track yet.
set -euo pipefail

files() { # Git also lists links, and files that were deleted or moved without it.
  git ls-files -z --cached --others --exclude-standard -- "$@" |
    while IFS= read -rd '' file; do [[ ! -f $file || -L $file ]] || printf '%s\0' "$file"; done
}

files '*.py' | xargs -0 -r ruff format --
files '*.sh' '*.bash' | xargs -0 -r shfmt --write --
