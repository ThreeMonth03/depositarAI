#!/usr/bin/env bash
# Hosted checks use a private Docker config. The CI image uses its plugin dir.
set -euo pipefail
# shellcheck source=scripts/ci/install/install-common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/install-common.sh"

mode=${2:---config}
case "$mode" in
  --config | --plugin-dir) ;;
  *)
    echo 'Expected --config or --plugin-dir.' >&2; exit 2
    ;;
esac
prepare_download "$1"
download_verified "$compose_url" "$compose_sha256" "$scratch/docker-compose"
chmod 700 "$scratch/docker-compose"
reported=$("$scratch/docker-compose" version --short)
[[ "$reported" == "$compose_version" ]] ||
  {
    echo 'Compose reports an unexpected version.' >&2; exit 1
  }
if [[ "$mode" == --plugin-dir ]]; then
  install -m 0755 -- "$scratch/docker-compose" "$destination/"
else
  compose_config="$(mktemp -d "$destination/depositar-compose.XXXXXX")"
  install -D -m 0700 -- "$scratch/docker-compose" "$compose_config/cli-plugins/docker-compose"
  reported=$(DOCKER_CONFIG="$compose_config" docker compose version --short)
  [[ "$reported" == "$compose_version" ]] ||
    {
      echo 'Docker CLI did not select the pinned Compose plugin.' >&2; exit 1
    }
  printf 'DOCKER_CONFIG=%s\n' "$compose_config"
fi
