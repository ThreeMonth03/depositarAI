#!/usr/bin/env bash
# Build the website and run its browser specs in the CI image: all of them, or
# the named ones, for example: bash scripts/ci/web/web-spec.sh tests/privacy.spec.ts
set -euo pipefail
cd web
# If a later step fails, make test must not copy the pictures of an earlier run.
rm -rf test-results
expected=$(jq -r '.browsers[] | select(.name == "chromium-headless-shell") |
  "\(.browserVersion) \(.revision)"' node_modules/playwright-core/browsers.json)
shell="${PLAYWRIGHT_BROWSERS_PATH:-/opt/browsers}"
shell+="/chromium_headless_shell-${expected##* }"
shell+=/chrome-headless-shell-linux64/chrome-headless-shell
if [[ ! $expected =~ ^[0-9.]+\ [0-9]+$ || ! -x $shell ]] ||
  ! reported=$("$shell" --version) ||
  [[ ${reported% } != *" ${expected% *}" ]]; then
  echo 'Playwright expects Chromium from the matching CI image.' >&2
  exit 1
fi
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
export WEB_SPEC=1 DEPOSITAR_APP_EVENTS=0 DEPOSITAR_TEST_TRACE_RUNTIME=1 \
  WEB_SHARED_SEARCHES_ROOT="$scratch/trace-fixture" WEB_TRACE_TTL_SECONDS=259200
# Vite's default loader writes to node_modules, which is read-only in local runs.
started=$SECONDS
npm run build -- --configLoader native
printf 'Build: %s s\n' "$((SECONDS - started))"
# Named specs run one after the other, so no spec has to run before them.
if (($#)); then
  set -- --workers 1 --no-deps "$@"
elif [[ -n ${WEB_SPEC_SHARD:-} ]]; then # On GitHub, two machines share the specs.
  set -- --shard "$WEB_SPEC_SHARD"
fi
started=$SECONDS
status=0
npm test -- "$@" || status=$?
printf 'Browser tests: %s s\n' "$((SECONDS - started))"
exit "$status"
