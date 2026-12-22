#!/usr/bin/env bash
set -euo pipefail
destination="${RUNNER_TEMP:?}/release-images"
mkdir -p "$destination"
python3 -B -m scripts.ci.release_oci bind "$destination" > "$destination/source-binding"
options=()
case "${IMAGE_NAME:?}" in
  conversation-api|web|reranker|opensearch-search|resource-extractor)
    options+=(--set "$IMAGE_NAME.output=type=docker,oci-mediatypes=true") ;;
esac
if [[ "$IMAGE_NAME" == resource-extractor ]]; then
  jar_cache="$RUNNER_TEMP/extractor-jar-cache"
  mkdir -p "$jar_cache"
  options+=(--allow "fs.read=$jar_cache" --set "resource-extractor.contexts.extractor-jar-cache=$jar_cache")
fi
# BuildKit merges exporter responses in output order for the directory index.
# Keep the OCI descriptor last and give both exporters the same media types.
SOURCE_REVISION="${GITHUB_SHA:?}" IMAGE_TAG="$GITHUB_SHA" \
  python3 -B scripts/ci/registry.py bake "$IMAGE_NAME" --builder depositar-api-ci \
  --provenance=false --sbom=false --allow "fs.write=$destination" \
  "${options[@]}" --set "$IMAGE_NAME.output=type=oci,oci-mediatypes=true,tar=false,dest=$destination/oci"
python3 -B -m scripts.ci.release_oci config "$destination/oci" > "$RUNNER_TEMP/image.id"
exec python3 -B -m scripts.ci.image_python_lock scan
