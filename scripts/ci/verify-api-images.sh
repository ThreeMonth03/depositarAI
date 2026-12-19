#!/usr/bin/env bash
set -euo pipefail
project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$project_dir"
# Reserve stdout for the two build IDs handed to the test stage.
exec 3>&1 >&2
verification_dir=$(mktemp -d)
trap 'rm -rf -- "$verification_dir"' EXIT
bash scripts/ci/check-api-context.sh "$verification_dir/context"

build_cache=()
if [[ -n "${CI_API_BUILDER:-}" ]]; then
  build_cache=(--builder "$CI_API_BUILDER" --load)
  if [[ -f "${CI_API_LAYER_CACHE:-}/index.json" ]]; then
    build_cache+=(--cache-from "type=local,src=$CI_API_LAYER_CACHE")
  fi
fi
id_pattern='^sha256:[0-9a-f]{64}$'

python3 -B scripts/ci/registry.py build "${build_cache[@]}" --iidfile "$verification_dir/runtime" -f deploy/docker/api/Dockerfile -t depositar-search-conversation:ci .
runtime_image=$(< "$verification_dir/runtime")
[[ "$runtime_image" =~ $id_pattern ]]
bash scripts/ci/runtime-imports.sh "$runtime_image" conversation
printf 'CI_API_CHECK check=runtime-imports image=%s\n' "$runtime_image"
production_paths=$(docker run --rm --pull never --interactive --runtime runc --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges --user "$(id -u):$(id -g)" \
  --cpus 2 --memory 2g --pids-limit 96 --entrypoint /usr/local/bin/python \
  "$runtime_image" -I -B - collect < scripts/ci/api_payload.py)
python3 -B -m scripts.ci.api_payload verify <<< "$production_paths"
printf 'CI_API_CHECK check=production-payload image=%s\n' "$runtime_image"
docker run --rm --pull never --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges \
  --mount "type=bind,src=$project_dir/search/tests/test_runtime_tls_defaults.py,dst=/app/search/tests/test_runtime_tls_defaults.py,readonly" \
  --mount "type=bind,src=$project_dir/scripts/ci/unittest_proof.py,dst=/app/unittest_proof.py,readonly" \
  "$runtime_image" python -B /app/unittest_proof.py runtime-tls -v search.tests.test_runtime_tls_defaults
printf 'CI_API_CHECK check=runtime-tls image=%s\n' "$runtime_image"
python3 -B scripts/ci/registry.py build "${build_cache[@]}" --iidfile "$verification_dir/tests" --target tests -f deploy/docker/api/Dockerfile -t depositar-search-api:ci .
test_image=$(< "$verification_dir/tests")
[[ "$test_image" =~ $id_pattern ]]
printf 'CI_API_CHECK check=build-image-ids runtime=%s tests=%s\n' "$runtime_image" "$test_image"
printf '%s %s\n' "$runtime_image" "$test_image" >&3
