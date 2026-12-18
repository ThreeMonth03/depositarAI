#!/usr/bin/env bash
set -euo pipefail
jar_cache="$RUNNER_TEMP/extractor-jar-cache"
rm -rf -- "$jar_cache"
mkdir -p "$jar_cache"
container=$(docker create "$(cat "$RUNNER_TEMP/image.id")")
trap 'docker rm "$container" >/dev/null' EXIT
docker cp "$container:/opt/depositarai-extractor/lib/." "$jar_cache/"
cd "$jar_cache"
LC_ALL=C sha256sum -- *.jar
