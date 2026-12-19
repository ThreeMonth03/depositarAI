#!/usr/bin/env bash
set -euo pipefail
shell_files=(
  scripts/ci/check-core-shell.sh
  scripts/ci/run-as-ci-user.sh
  scripts/ci/start-python-coverage.sh
  scripts/ci/test-integration.sh
  scripts/ci/install-compose.sh
  scripts/ci/install-test-engine.sh
  scripts/ci/install-registry-mirror.sh
  scripts/ci/runtime-imports.sh
  scripts/ci/web-browser.sh
  scripts/ci/web-fixture.sh
  scripts/ci/web-sessions.sh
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
"${SHELLCHECK_BINARY:-shellcheck}" --external-sources \
  --source-path=SCRIPTDIR --source-path=. "${shell_files[@]}"
