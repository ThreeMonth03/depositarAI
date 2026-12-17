#!/usr/bin/env bash
set -euo pipefail
project_dir=$PWD
shell_files=(
  scripts/ci/check-core-shell.sh
  scripts/ci/test-integration.sh
  scripts/ci/install-compose.sh
  scripts/ci/install-test-engine.sh
  scripts/ci/install-registry-mirror.sh
  scripts/ci/runtime-imports.sh
  scripts/ci/web-browser.sh
  scripts/ci/web-fixture.sh
  scripts/ci/python-unused.sh
  scripts/ci/python-lint.sh
  scripts/ci/install-gitleaks.sh
  scripts/ci/source-package.sh
  scripts/ci/source-restore.sh
  scripts/bootstrap-catalog.sh
  scripts/search-lib.sh
  scripts/ci/check-api-context.sh
  scripts/ci/verify-api-images.sh
  scripts/test-search-api.sh
  scripts/search-web.sh
  scripts/test-search-web.sh
)
for script in "${shell_files[@]}"; do
  bash -n "$script"
done
shellcheck_image='mirror.gcr.io/koalaman/shellcheck:v0.10.0@sha256:2097951f02e735b613f4a34de20c40f937a6c8f18ecb170612c88c34517221fb'
python3 -B scripts/ci/registry.py pull "$shellcheck_image"
docker run --rm --pull never --network none \
  --mount "type=bind,src=$project_dir,dst=/mnt,readonly" \
  "$shellcheck_image" \
  -x "${shell_files[@]}"
