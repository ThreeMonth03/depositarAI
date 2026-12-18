#!/usr/bin/env bash
bash scripts/ci/source-package.sh \
  "$RUNNER_TEMP/depositar-ai-release" "$GITHUB_SHA" "$GITLEAKS_BINARY"
