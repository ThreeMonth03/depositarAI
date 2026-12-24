#!/usr/bin/env bash
# Save the images and npm packages of the website for later jobs, or load them.
set -euo pipefail
shopt -s inherit_errexit
: "${RUNNER_TEMP:?}" "${GITHUB_RUN_ID:?}"

directory="$RUNNER_TEMP/web-fixture"
images=(depositar-search-api:ci depositar-search-web:ci depositar-search-web-nginx:ci)
manifest() {
  local head tree machine
  head=$(git rev-parse HEAD)
  tree=$(git rev-parse 'HEAD^{tree}')
  machine=$(uname -m)
  printf 'run=%s\nattempt=%s\nsha=%s\ntree=%s\nplatform=%s\n' \
    "$GITHUB_RUN_ID" "$1" "$head" "$tree" "$machine"
  sha256sum web/package-lock.json
}

same() {
  diff -q - <(printf '%s\n' "$2") <<< "$1"
}

image_ids() {
  docker image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}}' "${images[@]}"
}

case "$1" in
  save)
    : "${GITHUB_RUN_ATTEMPT:?}" "${GITHUB_OUTPUT:?}"
    mkdir -p "$directory"
    docker save "${images[@]}" | zstd -T0 -q -o "$directory/images.tar.zst"
    tar --zstd -cf "$directory/node-modules.tar.zst" -C web node_modules
    manifest "$GITHUB_RUN_ATTEMPT" > "$directory/manifest"
    image_ids >> "$directory/manifest"
    (cd "$directory" && sha256sum images.tar.zst node-modules.tar.zst > checksums)
    printf 'artifact=website-fixture-%s-%s\nattempt=%s\n' \
      "$GITHUB_RUN_ID" "$GITHUB_RUN_ATTEMPT" "$GITHUB_RUN_ATTEMPT" >> "$GITHUB_OUTPUT"
    ;;
  load)
    [[ "${CI_WEB_FIXTURE_ATTEMPT:?}" =~ ^[1-9][0-9]*$ ]]
    expected=$(manifest "$CI_WEB_FIXTURE_ATTEMPT")
    saved=$(head -n 6 "$directory/manifest")
    same "$expected" "$saved"
    (cd "$directory" && sha256sum --check checksums)
    docker load --input "$directory/images.tar.zst"
    actual_ids=$(image_ids)
    saved_ids=$(tail -n +7 "$directory/manifest")
    same "$saved_ids" "$actual_ids"
    case "$2" in
      private-website-nginx | private-website-oss-policy)
        tar --zstd -xf "$directory/node-modules.tar.zst" -C web
        ;;
      *) ;;
    esac
    ;;
  *) exit 64 ;;
esac
