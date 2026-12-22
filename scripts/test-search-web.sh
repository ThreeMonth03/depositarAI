#!/usr/bin/env bash
# Run one website job from scripts/ci/jobs.toml. private-website-fixture builds
# the images that every other job tests, so run it first.
set -euo pipefail
job=${1:-}
if [[ $# != 1 || $job != private-website-@(fixture|browser|oss-*) ]]; then
  echo 'Usage: test-search-web.sh private-website-{fixture|browser|oss-policy-common|...}' >&2
  exit 64
fi
printf 'CI_SUITE suite=%s\n' "$job"
project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$project_dir"
source scripts/ci/web-browser.sh
source scripts/ci/web-sessions.sh
ci_name="depositar-web-ci-$SRANDOM" # Containers can repeat a process ID.
browser_fixture_started=0
browser_pull_pid=''
browser_baseline=''
session_fixture=''
session_engine=()
store_compose=()
phase_name=setup
phase_started=$SECONDS
ci_started=$SECONDS
begin_phase() {
  printf 'CI_PHASE phase=%s seconds=%s exit=0\n' "$phase_name" "$((SECONDS - phase_started))"
  phase_name="$1"
  phase_started=$SECONDS
}
wait_for_browser_image() {
  local status=0
  wait "$browser_pull_pid" || status=$?
  browser_pull_pid=''
  return "$status"
}
cleanup() {
  local status=$?
  trap - EXIT
  if [[ -n "$browser_pull_pid" ]]; then
    # The registry supervisor terminates its active Docker process group.
    if jobs -pr | grep -qx "$browser_pull_pid"; then
      kill -TERM "$browser_pull_pid" 2>/dev/null || true
    fi
    wait "$browser_pull_pid" 2>/dev/null || true
  fi
  remove_browser_containers "$ci_name"
  if [[ -n "$session_fixture" ]]; then
    if [[ -f "$session_fixture/compose.json" ]] &&
      ! "${store_compose[@]}" down --timeout 5; then
      status=1
      printf 'Retained the Redis fixture after cleanup failed.\n' >&2
    else
      rm -rf -- "$session_fixture"
    fi
  fi
  if [[ -n "$browser_baseline" ]]; then
    rm -rf -- "$browser_baseline"
  fi
  printf 'CI_PHASE phase=%s seconds=%s exit=%s\n' "$phase_name" "$((SECONDS - phase_started))" "$status"
  printf 'CI_TOTAL seconds=%s exit=%s\n' "$((SECONDS - ci_started))" "$status"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

build_images() {
  begin_phase python-images
  IMAGE_TAG=ci python3 -B scripts/ci/registry.py bake api-tests --load
  IMAGE_TAG=ci python3 -B scripts/ci/registry.py bake conversation-api --load
  bash scripts/ci/runtime-imports.sh depositar-search-conversation:ci conversation
  begin_phase npm
  prepare_npm
  local gid
  gid=$(id -g)
  docker run --rm --pull never --user "$UID:$gid" -e npm_config_cache=/tmp/npm \
    --mount "type=bind,src=$npm_cache_dir,dst=/tmp/npm" \
    --mount "type=bind,src=$project_dir/web,dst=/web" --workdir /web \
    --mount "type=bind,src=$project_dir/scripts/ci/install-npm.sh,dst=/install-npm.sh,readonly" \
    "$node_image" bash /install-npm.sh /web --prefer-offline
  begin_phase web-image
  SOURCE_REVISION="$(git rev-parse HEAD)"
  export SOURCE_REVISION
  IMAGE_TAG=ci python3 -B scripts/ci/registry.py bake web --load
  IMAGE_TAG=ci python3 -B scripts/ci/registry.py bake web-nginx --load
  bash scripts/ci/runtime-imports.sh depositar-search-web:ci web
}
prepare_npm() {
  node_image="mirror.gcr.io/library/$(python3 -B -m search.operations.dockerfile deploy/docker/web-nginx/Dockerfile node-base)"
  npm_cache_dir="${CI_NPM_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/depositar-ai/npm}"
  [[ "$npm_cache_dir" == /* && "$npm_cache_dir" != *,* && \
    "$npm_cache_dir" != *$'\n'* && "$npm_cache_dir" != *$'\r'* ]] || {
    echo 'Error: npm cache must be an absolute path without commas or line breaks' >&2
    exit 1
  }
  mkdir -p -- "$npm_cache_dir"
  python3 -B scripts/ci/registry.py pull "$node_image"
}

if [[ "$job" == private-website-fixture ]]; then
  build_images
  exit 0
fi
browser_image='mcr.microsoft.com/playwright:v1.66.0-noble@sha256:34fd38488e4367bb217f88795119f8f07eb2822ee8684d7f24d3430945319bbe'
if [[ "$job" == @(private-website-browser|private-website-oss-policy) ]]; then
  # Start the bounded image check and download while the other steps run.
  python3 -B scripts/ci/registry.py background-pull "$browser_image" &
  browser_pull_pid=$!
fi
if [[ -n "${CI_WEB_FIXTURE_ATTEMPT:-}" ]]; then
  bash scripts/ci/web-fixture.sh load "$job"
fi
case "$job" in
  private-website-browser)
    if [[ -n "${CI_WEB_VISUAL_BASE:-}" ]]; then prepare_npm; fi
    run_browser_fixture "$ci_name" "$project_dir" "$browser_image" "${node_image:-}" "${npm_cache_dir:-}"
    ;;
  private-website-oss-policy-common)
    begin_phase shared-sessions
    run_shared_sessions "$project_dir"
    begin_phase intranet-and-bootstrap
    gateway_image=$(docker image inspect --format '{{.Id}}' depositar-search-web-nginx:ci)
    DEPOSITAR_TEST_GATEWAY_IMAGE="$gateway_image" bash scripts/ci/run-pytest.sh "$job"
    ;;
  *)
    # Exercise actual OSS authentication/counters with a disposable HTTPS identity
    # provider and a deterministic CPU upstream. No production service or GPU is used.
    begin_phase public-entry-images
    python3 -B -m scripts.ci.web_images "$job"
    if [[ -n "$browser_pull_pid" ]]; then wait_for_browser_image; fi
    begin_phase public-entry-runtime
    DEPOSITAR_TEST_ANUBIS_BROWSER_IMAGE="$browser_image" bash scripts/ci/run-pytest.sh "$job"
    ;;
esac
