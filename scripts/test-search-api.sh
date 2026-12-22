#!/usr/bin/env bash
set -euo pipefail
project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$project_dir"
# Build IDs keep both profiles bound to the images from verification even
# when a different checkout retags them.
image_pair='^(sha256:[0-9a-f]{64}) (sha256:[0-9a-f]{64})$'
if [[ ! "${API_IMAGE_IDS:-}" =~ $image_pair ]]; then
  echo 'API_IMAGE_IDS must contain the runtime and test IDs from verify-api-images.' >&2
  exit 64
fi
runtime_image="${BASH_REMATCH[1]}"
test_image="${BASH_REMATCH[2]}"
# Product roots cover new modules and tests without a parallel file list.
lint_roots=(search scripts tests deploy/docker)
for lint_action in check format; do
  lint_options=(--config ruff.toml --no-cache)
  if [[ "$lint_action" == format ]]; then lint_options+=(--check); fi
  docker run --rm --pull never --network none --user "$(id -u):$(id -g)" --workdir /source \
    --mount "type=bind,src=$project_dir,dst=/source,readonly" \
    "$test_image" ruff "$lint_action" "${lint_options[@]}" "${lint_roots[@]}"
  printf 'CI_API_CHECK check=ruff-%s image=%s\n' "$lint_action" "$test_image"
done
source scripts/ci/run-pytest.sh
pytest_selection --api-checkout
docker run --rm --pull never --network none --user "$(id -u):$(id -g)" --workdir /source \
  --mount "type=bind,src=$project_dir,dst=/source,readonly" \
  "$test_image" python -m pytest -v --durations=25 "${pytest_args[@]}"
printf 'CI_API_CHECK check=checkout-tests image=%s\n' "$test_image"
# Use the hosted archive when supplied and the local source tree otherwise.
staging_source="${CI_CATALOG_STAGING_SOURCE:-$project_dir}"
docker run --rm --pull never --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges --user "$(id -u):$(id -g)" --workdir /source \
  --tmpfs /tmp:rw,nosuid,nodev,size=64m,mode=1777 \
  --mount "type=bind,src=$staging_source,dst=/source,readonly" \
  -e CI_CATALOG_STAGING_REVISION \
  "$runtime_image" python -B -m scripts.ci.unittest_proof catalog-staging -v \
    tests.unit.catalog.test_existing_service
printf 'CI_API_CHECK check=catalog-staging image=%s\n' "$runtime_image"
docker run --rm --pull never --network none --user "$(id -u):$(id -g)" --workdir /source \
  --mount "type=bind,src=$project_dir,dst=/source,readonly" \
  "$test_image" bash scripts/ci/python-unused.sh
printf 'CI_API_CHECK check=unused-code image=%s\n' "$test_image"
docker run --rm --pull never --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges --user "$(id -u):$(id -g)" \
  --cpus 2 --memory 2g --pids-limit 96 \
  --tmpfs /tmp:rw,nosuid,nodev,size=32m,mode=1777 \
  --mount "type=bind,src=$project_dir/search/tests,dst=/app/search/tests,readonly" \
  --mount "type=bind,src=$project_dir/search/catalog/build,dst=/app/search/catalog/build,readonly" \
  --mount "type=bind,src=$project_dir/search/web,dst=/app/search/web,readonly" \
  --mount "type=bind,src=$project_dir/search/trace,dst=/app/search/trace,readonly" \
  --mount "type=bind,src=$project_dir/search/operations/shared/private_io.py,dst=/app/search/operations/shared/private_io.py,readonly" \
  --mount "type=bind,src=$project_dir/search/operations/shared/paths.py,dst=/app/search/operations/shared/paths.py,readonly" \
  --mount "type=bind,src=$project_dir/scripts/ci/run-pytest.sh,dst=/app/scripts/ci/run-pytest.sh,readonly" \
  --mount "type=bind,src=$project_dir/conftest.py,dst=/app/conftest.py,readonly" \
  --mount "type=bind,src=$project_dir/pyproject.toml,dst=/app/pyproject.toml,readonly" \
  "$test_image" bash scripts/ci/run-pytest.sh --search-image
printf 'CI_API_CHECK check=in-image-tests image=%s\n' "$test_image"
