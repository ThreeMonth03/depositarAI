#!/usr/bin/env bash
# Build the API image and check what only the built image can prove: its
# files, imports and libraries, and that the real API starts in it.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
work=$(mktemp -d "${RUNNER_TEMP:?}/api-image.XXXXXX")
trap 'rm -rf -- "$work"' EXIT
bash scripts/ci/check-api-context.sh "$work/context"

build_cache=()
if [[ -n "${CI_API_BUILDER:-}" ]]; then
  build_cache=(--builder "$CI_API_BUILDER")
  if [[ -f "${CI_API_LAYER_CACHE:-}/index.json" ]]; then
    build_cache+=(--allow "fs.read=$CI_API_LAYER_CACHE" --set "*.cache-from=type=local,src=$CI_API_LAYER_CACHE")
  fi
fi
IMAGE_TAG=ci python3 -B scripts/ci/registry.py bake conversation-api --load \
  --metadata-file "$work/build.json" "${build_cache[@]}"
# The build ID stays correct even if another checkout reuses the tag.
image=$(python3 -B scripts/ci/registry.py image-id "$work/build.json" conversation-api)
gid=$(id -g)
revision=$(git rev-parse HEAD)

bash scripts/ci/runtime-imports.sh "$image" conversation
sandbox=(--rm --pull never --network none --read-only --cap-drop ALL
  --security-opt no-new-privileges --user "$UID:$gid"
  --cpus 2 --memory 2g --pids-limit 96)
paths=$(docker run "${sandbox[@]}" --interactive --runtime runc --entrypoint /usr/local/bin/python \
  "$image" -I -B - collect < scripts/ci/api_payload.py)
python3 -B -m scripts.ci.api_payload verify <<< "$paths"

# The catalog test checks its source mount against this archive of the commit.
mkdir "$work/source"
git archive --output="$work/source/.source.tar" "$revision"
tar -xf "$work/source/.source.tar" -C "$work/source"
docker run "${sandbox[@]}" --workdir /source \
  --tmpfs /tmp:rw,nosuid,nodev,size=64m,mode=1777 \
  --mount "type=bind,src=$work/source,dst=/source,readonly" \
  --env "CI_CATALOG_STAGING_REVISION=$revision" \
  "$image" python -B -m scripts.ci.unittest_proof \
  tests.deployment.edge_tls.test_runtime_tls_defaults \
  tests.deployment.images.test_api_start \
  tests.catalog.test_existing_service
