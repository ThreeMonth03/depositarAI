#!/usr/bin/env bash
bash scripts/ci/source-restore.sh \
  "$RUNNER_TEMP/depositar-ai-release" "$GITHUB_SHA" \
  "$RUNNER_TEMP/depositar-ai-source-restore"
