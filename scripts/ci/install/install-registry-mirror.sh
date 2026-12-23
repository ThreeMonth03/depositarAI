#!/usr/bin/env bash
# Preserve canonical image references used by the integration fixtures.
set -euo pipefail

[[ "${RUNNER_ENVIRONMENT:-}" == github-hosted ]]
# shellcheck source=scripts/ci/install/install-common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/install-common.sh"
prepare_download "$1"
readonly mirror='https://mirror.gcr.io'
readonly config='/etc/docker/daemon.json'
pending="$scratch/daemon.json"

if sudo test -e "$config"; then
  sudo cat "$config"
else
  printf '{}\n'
fi | jq --arg mirror "$mirror" '."registry-mirrors" = [$mirror]' > "$pending"
sudo dockerd --validate --config-file "$pending"
sudo install -m 0600 -- "$pending" "$config"
sudo systemctl reload docker.service

for attempt in 1 2 3 4 5; do
  if mirrors=$(docker -H unix:///var/run/docker.sock info --format '{{json .RegistryConfig.Mirrors}}') &&
    [[ "$mirrors" == "[\"$mirror/\"]" ]]; then
    printf 'Docker Hub pull mirror: %s\n' "$mirror" >&2
    exit 0
  fi
  sleep "$attempt"
done
printf 'Docker Engine did not load the Docker Hub mirror %s\n' "$mirror" >&2
exit 1
