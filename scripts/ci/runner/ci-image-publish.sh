#!/usr/bin/env bash
# Give GitHub the digest of the CI image. Build and upload the image if it is missing.
set -euo pipefail
export PYTHONPATH="$PWD/src"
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

published_digest() { # Print nothing if the image is missing.
  if [[ ${GITHUB_REF:?} == refs/heads/main ]]; then
    # The checks of main run only in an image that main built and signed.
    python3 -B -m depositarai.operations.image_registry ci "$IMAGE_KEY"
  elif docker pull --platform linux/amd64 "$tag" > "$DOCKER_CONFIG/pull" 2>&1; then
    awk '/^Digest: / { print $2 }' "$DOCKER_CONFIG/pull"
  elif ! grep -Eqi 'manifest unknown|name unknown' "$DOCKER_CONFIG/pull" &&
    ! grep -Fq "$tag: not found" "$DOCKER_CONFIG/pull"; then
    printf 'Could not pull required CI image %s.\n' "$tag" >&2
    cat "$DOCKER_CONFIG/pull" >&2
    return 1
  fi
}

# A run on main can start before main-push.yml publishes a new recipe's image.
# The job stops after 30 minutes. When Ubuntu's snapshot server is slow, a build
# takes more than 15.
deadline=$((SECONDS + 1740))
publish=false
digest=$(published_digest)
while [[ -z $digest ]]; do
  if [[ ${ALLOW_CI_IMAGE_PUSH:-false} == true ]]; then
    publish=true
    break
  fi
  if [[ ${WAIT_FOR_CI_IMAGE:-false} != true ]] || ((SECONDS >= deadline)); then
    printf 'Required CI image %s is missing. This event cannot publish it.\n' "$tag" >&2
    # A pull request from a fork gets no right to write to our registry.
    echo 'Test the change with make ci-dev, and ask the maintainer to publish the image.' >&2
    exit 1
  fi
  sleep 15
  digest=$(published_digest)
done

if [[ $publish == true ]]; then
  buildkit_image=$(python3 -B -m depositarai.operations.dockerfile \
    deploy/docker/ci/Dockerfile buildkit-base)
  bash scripts/ci/install/install-tool.sh buildx "$DOCKER_CONFIG/cli-plugins"
  python3 -B scripts/ci/images/registry.py pull "$buildkit_image"
  docker buildx create --name depositarai-ci --driver docker-container \
    --driver-opt "image=$buildkit_image" --buildkitd-flags ''
  CI_IMAGE_TAG="$tag" docker buildx bake --builder depositarai-ci -f deploy/docker/bake.json \
    --set "ci.labels.io.depositar.ai.recipe=$IMAGE_KEY" \
    --provenance=false --sbom=false --push --metadata-file "$DOCKER_CONFIG/build.json" ci
  digest=$(jq -er '.ci."containerimage.digest"' "$DOCKER_CONFIG/build.json")
fi

if [[ ! $digest =~ ^sha256:[0-9a-f]{64}$ ]]; then
  printf 'Registry did not return a valid CI image digest for %s.\n' "$tag" >&2
  exit 1
fi
printf 'image=%s@%s\n' "$repository" "$digest" >> "${GITHUB_OUTPUT:?}"
if [[ $publish == true && $GITHUB_REF == refs/heads/main ]]; then
  # The next step signs this digest and reads the registry login from here.
  install -D -m 0600 "$DOCKER_CONFIG/config.json" "$HOME/.docker/config.json"
  printf 'new_digest=%s\n' "$digest" >> "$GITHUB_OUTPUT"
fi
