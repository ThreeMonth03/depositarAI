#!/usr/bin/env bash
# Run one website job from scripts/ci/jobs.toml. private-website-fixture builds
# the images that every other job tests, so run it first.
set -euo pipefail
job=${1:-}
if [[ $# != 1 || $job != private-website-@(fixture|nginx|oss-*) ]]; then
  echo 'Usage: test-search-web.sh private-website-{fixture|nginx|oss-policy-common|...}' >&2
  exit 64
fi
printf 'CI_SUITE suite=%s\n' "$job"
project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
cd "$project_dir"
source scripts/ci/web/web-browser.sh
source scripts/ci/web/web-build.sh
source scripts/ci/web/web-sessions.sh
ci_name="depositar-web-ci-$SRANDOM" # Containers can repeat a process ID.
browser_fixture_started=0
browser_pull_pid=''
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
      kill -TERM "$browser_pull_pid" 2> /dev/null || true
    fi
    wait "$browser_pull_pid" 2> /dev/null || true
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
  printf 'CI_PHASE phase=%s seconds=%s exit=%s\n' "$phase_name" "$((SECONDS - phase_started))" "$status"
  printf 'CI_TOTAL seconds=%s exit=%s\n' "$((SECONDS - ci_started))" "$status"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

if [[ "$job" == private-website-fixture ]]; then
  build_images "$project_dir"
  exit 0
fi
browser_image='mcr.microsoft.com/playwright:v1.66.0-noble@sha256:34fd38488e4367bb217f88795119f8f07eb2822ee8684d7f24d3430945319bbe'
if [[ "$job" == @(private-website-nginx|private-website-oss-policy) ]]; then
  # Start the bounded image check and download while the other steps run.
  python3 -B scripts/ci/images/registry.py background-pull "$browser_image" &
  browser_pull_pid=$!
fi
if [[ -n "${CI_WEB_FIXTURE_ATTEMPT:-}" ]]; then
  bash scripts/ci/web/web-fixture.sh load "$job"
fi
if [[ "$job" == private-website-nginx ]]; then
  run_browser_fixture "$ci_name" "$project_dir" "$browser_image"
  exit 0
fi
if [[ "$job" == private-website-oss-policy-common ]]; then
  begin_phase shared-sessions
  run_shared_sessions "$project_dir"
fi
# Exercise actual OSS authentication/counters with a disposable HTTPS identity
# provider and a deterministic CPU upstream. No production service or GPU is used.
begin_phase public-entry-images
python3 -B -m scripts.ci.web.web_images "$job"
if [[ -n "$browser_pull_pid" ]]; then wait_for_browser_image; fi
begin_phase public-entry-runtime
gateway_image=$(docker image inspect --format '{{.Id}}' depositar-search-web-nginx:ci)
export DEPOSITAR_TEST_GATEWAY_IMAGE=$gateway_image
DEPOSITAR_TEST_ANUBIS_BROWSER_IMAGE="$browser_image" bash scripts/ci/runner/run-pytest.sh "$job"
