#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
[[ ${IMAGE_KEY:?} =~ ^[0-9a-f]{64}$ ]]
[[ ${GITHUB_REPOSITORY_OWNER:?} =~ ^[a-zA-Z0-9-]+$ ]]
repository="ghcr.io/${GITHUB_REPOSITORY_OWNER,,}/depositarai-ci"
tag="$repository:$IMAGE_KEY"

DOCKER_CONFIG=$(mktemp -d)
export DOCKER_CONFIG
trap 'rm -rf -- "$DOCKER_CONFIG"' EXIT
if ! printf '%s' "${GITHUB_TOKEN:?}" |
  docker login ghcr.io --username "${GITHUB_ACTOR:?}" --password-stdin; then
  printf 'Registry login failed for required CI image %s.\n' "$tag" >&2
  exit 1
fi
unset GITHUB_TOKEN

# A read-only workflow can start before CI publishes a new recipe's image.
deadline=$((SECONDS + 600))
publish=false
while ! docker pull --platform linux/amd64 "$tag" >"$DOCKER_CONFIG/pull" 2>&1; do
  if ! grep -Eqi 'manifest unknown|name unknown' "$DOCKER_CONFIG/pull" &&
    ! grep -Fq "$tag: not found" "$DOCKER_CONFIG/pull"; then
    printf 'Could not pull required CI image %s.\n' "$tag" >&2
    cat "$DOCKER_CONFIG/pull" >&2
    exit 1
  fi
  if [[ ${ALLOW_CI_IMAGE_PUSH:-false} == true ]]; then
    publish=true
    break
  fi
  if [[ ${WAIT_FOR_CI_IMAGE:-false} != true ]] || ((SECONDS >= deadline)); then
    printf 'Required CI image %s is missing. This event cannot publish it.\n' "$tag" >&2
    exit 1
  fi
  sleep 15
done

if [[ $publish == true ]]; then
  # shellcheck source=scripts/ci/tools.env
  source scripts/ci/tools.env
  bash scripts/ci/install-buildx.sh "$DOCKER_CONFIG/cli-plugins"
  python3 -B scripts/ci/registry.py pull "$buildkit_image"
  docker buildx create --name depositarai-ci --driver docker-container \
    --driver-opt "image=$buildkit_image" --buildkitd-flags ''
  docker buildx build --builder depositarai-ci --platform linux/amd64 \
    --provenance=false --sbom=false --push --tag "$tag" \
    --metadata-file "$DOCKER_CONFIG/build.json" \
    --file deploy/docker/ci/Dockerfile .
  digest=$(jq -er '."containerimage.digest"' "$DOCKER_CONFIG/build.json")
else
  digest=$(awk '/^Digest: / { print $2 }' "$DOCKER_CONFIG/pull")
fi

if [[ ! $digest =~ ^sha256:[0-9a-f]{64}$ ]]; then
  printf 'Registry did not return a valid CI image digest for %s.\n' "$tag" >&2
  exit 1
fi
printf 'image=%s@%s\ndigest=%s\n' "$repository" "$digest" "$digest" >> "${GITHUB_OUTPUT:?}"
