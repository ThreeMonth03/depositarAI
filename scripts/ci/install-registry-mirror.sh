#!/usr/bin/env bash
# Preserve canonical image references used by the integration fixtures.
set -euo pipefail

[[ "${GITHUB_ACTIONS:-}" == true && "${RUNNER_ENVIRONMENT:-}" == github-hosted ]]
[[ "${RUNNER_OS:-}" == Linux && -d "${RUNNER_TEMP:-}" ]]
readonly mirror='https://mirror.gcr.io'
readonly config='/etc/docker/daemon.json'
pending="$(mktemp "$RUNNER_TEMP/depositar-docker.XXXXXX.json")"
trap 'rm -f -- "$pending"' EXIT

if sudo test -e "$config"; then
  sudo cat "$config"
else
  printf '{}\n'
fi | jq --arg mirror "$mirror" '."registry-mirrors" = [$mirror]' >"$pending"
sudo dockerd --validate --config-file "$pending"
sudo install -m 0600 -- "$pending" "$config"
sudo systemctl reload docker.service

for attempt in 1 2 3 4 5; do
  if [[ "$(docker -H unix:///var/run/docker.sock info --format '{{json .RegistryConfig.Mirrors}}')" == "[\"$mirror/\"]" ]]; then
    printf 'Docker Hub pull mirror: %s\n' "$mirror"
    exit 0
  fi
  sleep "$attempt"
done
printf 'Docker Engine did not load the Docker Hub mirror %s\n' "$mirror" >&2
exit 1
