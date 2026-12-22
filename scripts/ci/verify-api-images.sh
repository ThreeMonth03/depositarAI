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
  build_cache=(--builder "$CI_API_BUILDER")
  if [[ -f "${CI_API_LAYER_CACHE:-}/index.json" ]]; then
    build_cache+=(--allow "fs.read=$CI_API_LAYER_CACHE" --set "*.cache-from=type=local,src=$CI_API_LAYER_CACHE")
  fi
fi
id_pattern='^sha256:[0-9a-f]{64}$'

IMAGE_TAG=ci python3 -B scripts/ci/registry.py bake conversation-api --load \
  --metadata-file "$verification_dir/conversation-api.json" "${build_cache[@]}"
runtime_image=$(jq -er '.["conversation-api"]["containerimage.config.digest"]' "$verification_dir/conversation-api.json")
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
  --mount "type=bind,src=$project_dir/tests,dst=/app/tests,readonly" \
  --mount "type=bind,src=$project_dir/scripts/ci/unittest_proof.py,dst=/app/unittest_proof.py,readonly" \
  "$runtime_image" python -B /app/unittest_proof.py runtime-tls -v tests.deployment.edge_tls.test_runtime_tls_defaults
printf 'CI_API_CHECK check=runtime-tls image=%s\n' "$runtime_image"
IMAGE_TAG=ci python3 -B scripts/ci/registry.py bake api-tests --load \
  --metadata-file "$verification_dir/api-tests.json" "${build_cache[@]}"
test_image=$(jq -er '.["api-tests"]["containerimage.config.digest"]' "$verification_dir/api-tests.json")
[[ "$test_image" =~ $id_pattern ]]
printf 'CI_API_CHECK check=build-image-ids runtime=%s tests=%s\n' "$runtime_image" "$test_image"
printf '%s %s\n' "$runtime_image" "$test_image" >&3
