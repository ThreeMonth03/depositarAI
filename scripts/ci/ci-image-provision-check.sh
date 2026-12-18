#!/bin/sh
# Exercise the hosted provisioning command and apply the runner's PATH updates.
set -eu
mkdir -p "$(dirname -- "$GITHUB_ENV")"
: > "$GITHUB_ENV"
: > "$GITHUB_PATH"
bash scripts/ci/ci-image-env.sh "$GITHUB_WORKSPACE" "$ENV_CACHE_HIT"
test -s "$CI_ENV/inventory.json"
test "$(readlink /opt/ci-runtime/source)" = "$GITHUB_WORKSPACE"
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
test "$(command -v promtool)" = "$fixture_bin/promtool"
printf 'Hosted provisioning passed (cache hit: %s)\n' "${ENV_CACHE_HIT:-false}"
