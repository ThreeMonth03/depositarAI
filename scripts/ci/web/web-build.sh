#!/usr/bin/env bash
# Sourced by test-search-web.sh to build the images that the website jobs test.

build_images() {
  local project_dir=$1 gid
  gid=$(id -g)
  begin_phase python-images
  IMAGE_TAG=ci python3 -B scripts/ci/images/registry.py bake api-tests --load
  IMAGE_TAG=ci python3 -B scripts/ci/images/registry.py bake conversation-api --load
  bash scripts/ci/images/runtime-imports.sh depositar-search-conversation:ci conversation
  begin_phase npm
  prepare_npm
  docker run --rm --pull never --user "$UID:$gid" -e npm_config_cache=/tmp/npm \
    --mount "type=bind,src=$npm_cache_dir,dst=/tmp/npm" \
    --mount "type=bind,src=$project_dir/web,dst=/web" --workdir /web \
    --mount "type=bind,src=$project_dir/scripts/ci/install/install-npm.sh,dst=/install-npm.sh,readonly" \
    "$node_image" bash /install-npm.sh /web --prefer-offline
  begin_phase web-image
  SOURCE_REVISION="$(git rev-parse HEAD)"
  export SOURCE_REVISION
  IMAGE_TAG=ci python3 -B scripts/ci/images/registry.py bake web --load
  IMAGE_TAG=ci python3 -B scripts/ci/images/registry.py bake web-nginx --load
  bash scripts/ci/images/runtime-imports.sh depositar-search-web:ci web
}

prepare_npm() {
  node_image="mirror.gcr.io/library/$(python3 -B -m depositarai.operations.dockerfile deploy/docker/web-nginx/Dockerfile node-base)"
  npm_cache_dir="${CI_NPM_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/depositar-ai/npm}"
  [[ "$npm_cache_dir" == /* && "$npm_cache_dir" != *,* &&
    "$npm_cache_dir" != *$'\n'* && "$npm_cache_dir" != *$'\r'* ]] || {
      echo 'Error: npm cache must be an absolute path without commas or line breaks' >&2
      exit 1
    }
  mkdir -p -- "$npm_cache_dir"
  python3 -B scripts/ci/images/registry.py pull "$node_image"
}
