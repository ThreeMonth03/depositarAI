#!/usr/bin/env bash
# Exercise the hosted provisioning command and apply the runner's PATH updates.
set -euo pipefail
: "${GITHUB_ENV:?}" "${GITHUB_PATH:?}" "${GITHUB_WORKSPACE:?}" "${RUNNER_TEMP:?}" "${CI_ENV:?}"
mkdir -p "$(dirname -- "$GITHUB_ENV")"
: > "$GITHUB_ENV"
: > "$GITHUB_PATH"
if [[ "$#" -gt 0 ]]; then
    # The host checkout stays read-only. Replay ownership on a tmpfs copy.
    mkdir -p "$GITHUB_WORKSPACE"
    cd "$GITHUB_WORKSPACE"
    cp -a --no-preserve=ownership -- "$1/." .
    runner_uid=$(stat -c '%u' -- "$1")
    chown -- "$runner_uid" . "$RUNNER_TEMP"
    [[ ! -O . ]]
    if git rev-parse --git-dir > /dev/null 2> "$GITHUB_ENV.git-error"; then
        echo 'CI fixture accepted a runner-owned checkout before provisioning' >&2
        exit 1
    fi
    grep -Fq 'detected dubious ownership' "$GITHUB_ENV.git-error"
    if [[ "${ENV_CACHE_HIT?}" != true ]]; then
        : > "$CI_ENV/.partial"
    fi
fi
bash scripts/ci/runner/ci-image-env.sh "$GITHUB_WORKSPACE" "$ENV_CACHE_HIT"
if [[ "$#" -gt 0 ]]; then
    [[ -O . && ! -O "$RUNNER_TEMP" ]]
    test ! -e "$CI_ENV/.partial"
    git rev-parse --git-dir >/dev/null
fi
test -s "$CI_ENV/inventory.json"
source_link=$(readlink /opt/ci-runtime/source)
test "$source_link" = "$GITHUB_WORKSPACE"
if grep -q '^PATH=' "$GITHUB_ENV"; then
    echo 'CI provisioning must register directories through GITHUB_PATH' >&2
    exit 1
fi
fixture_bin="$CI_ENV/fixtures/observability"
grep -Fxq "$fixture_bin" "$GITHUB_PATH"
grep -Fxq "OBSERVABILITY_FIXTURE_MMDB=$fixture_bin/country.mmdb" "$GITHUB_ENV"
schema_dir="$CI_ENV/fixtures/k3s-staging-schemas"
grep -Fxq "K3S_STAGING_SCHEMAS=$schema_dir" "$GITHUB_ENV"
while IFS= read -r directory; do
    export PATH="$directory:$PATH"
done < "$GITHUB_PATH"
for tool in git python3 npm; do
    command -v "$tool" >/dev/null
done
promtool=$(command -v promtool)
test "$promtool" = "$fixture_bin/promtool"
if [[ "$#" -gt 0 && "${ENV_CACHE_HIT?}" = true ]]; then
    bash scripts/ci/ci.sh secret-scan
fi
printf 'Hosted provisioning passed (cache hit: %s)\n' "${ENV_CACHE_HIT:-false}"
