#!/usr/bin/env bash
set -euo pipefail

project_dir="$1"
node_image="$2"

docker run --rm --network none --user "$(id -u):$(id -g)" --workdir /repo \
  --mount "type=bind,src=$project_dir,dst=/repo,readonly" \
  depositar-search-api:ci python -B -m scripts.ci.export_web_schema |
  docker run --rm -i --network none --pull never --user "$(id -u):$(id -g)" \
    --mount "type=bind,src=$project_dir/web,dst=/web" --workdir /web "$node_image" \
    bash -ec 'node generate-contract.js /dev/stdin --check && npm run test:typecheck'
