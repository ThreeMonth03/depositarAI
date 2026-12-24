#!/usr/bin/env bash
# Build the handbook website into a folder. A warning fails the build.
set -euo pipefail
site=${1:?Usage: build-handbook.sh FOLDER}
"${DOCS_PYTHON:-python3}" -m mkdocs build --strict --site-dir "$site"
