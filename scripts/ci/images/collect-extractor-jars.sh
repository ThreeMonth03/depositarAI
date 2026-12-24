#!/usr/bin/env bash
# Copy the JAR files out of the new extractor image, for the cache of the next build.
set -euo pipefail
: "${RUNNER_TEMP:?}"
jar_cache="$RUNNER_TEMP/extractor-jar-cache"
rm -rf -- "$jar_cache"
mkdir -p "$jar_cache"
image=$(cat "$RUNNER_TEMP/image.id")
container=$(docker create "$image")
trap 'docker rm "$container" >/dev/null' EXIT
docker cp "$container:/opt/depositarai-extractor/lib/." "$jar_cache/"
cd "$jar_cache"
LC_ALL=C sha256sum -- *.jar
