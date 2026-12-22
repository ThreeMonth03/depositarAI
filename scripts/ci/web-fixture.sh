#!/usr/bin/env bash
set -euo pipefail

directory="$RUNNER_TEMP/web-fixture"
images=(depositar-search-api:ci depositar-search-web:ci depositar-search-web-nginx:ci)
manifest() {
  printf 'run=%s\nattempt=%s\nsha=%s\ntree=%s\nplatform=%s\n' \
    "$GITHUB_RUN_ID" "$1" "$(git rev-parse HEAD)" "$(git rev-parse 'HEAD^{tree}')" "$(uname -m)"
  sha256sum web/package-lock.json
}

image_ids() {
  docker image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}}' "${images[@]}"
}

case "$1" in
  save)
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
    [[ "$CI_WEB_FIXTURE_ATTEMPT" =~ ^[1-9][0-9]*$ ]]
    diff -q <(manifest "$CI_WEB_FIXTURE_ATTEMPT") <(head -n 6 "$directory/manifest")
    (cd "$directory" && sha256sum --check checksums)
    docker load --input "$directory/images.tar.zst"
    actual_ids="$(image_ids)"
    diff -q - <(tail -n +7 "$directory/manifest") <<< "$actual_ids"
    case "$2" in
      private-website-browser|private-website-oss-policy)
        tar --zstd -xf "$directory/node-modules.tar.zst" -C web ;;
      *) ;;
    esac
    ;;
  *) exit 64 ;;
esac
