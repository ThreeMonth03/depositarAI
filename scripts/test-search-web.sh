#!/usr/bin/env bash
set -euo pipefail
usage='Usage: test-search-web.sh [--suite {all|oss|oss-policy|oss-policy-common|oss-policy-anubis|oss-policy-native|oss-policy-runtime|oss-gateway|oss-gateway-a|oss-gateway-b|browser}]'
suite=all
if [[ "$#" != 0 ]]; then
  if [[ "$#" != 2 || "$1" != --suite ]]; then
    echo "$usage" >&2
    exit 64
  fi
  suite="$2"
fi
case "$suite" in
  all|oss|oss-policy|oss-policy-common|oss-policy-anubis|oss-policy-native|oss-policy-runtime|oss-gateway|oss-gateway-a|oss-gateway-b|browser) ;;
  *)
    echo "$usage" >&2
    exit 64
    ;;
esac
printf 'CI_SUITE suite=%s\n' "$suite"
case "$suite" in
  oss-policy-anubis)
    public_entry='oss_policy_anubis and not (oss_policy_native or oss_policy_runtime)' ;;
  oss-policy-native) public_entry=oss_policy_native ;;
  oss-policy-runtime) public_entry=oss_policy_runtime ;;
  oss-policy) public_entry='oss_policy_anubis or oss_policy_runtime' ;;
  oss-gateway-a) public_entry=oss_gateway_a ;;
  oss-gateway-b) public_entry=oss_gateway_b ;;
  oss-gateway) public_entry='oss_gateway_a or oss_gateway_b' ;;
  *) public_entry='oss_policy_anubis or oss_policy_runtime or oss_gateway_a or oss_gateway_b' ;;
esac
project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$project_dir"
source scripts/ci/web-browser.sh
ci_name="depositar-web-ci-$$"
browser_fixture_started=0
browser_pull_pid=''
browser_baseline=''
session_fixture=''
session_engine=()
store_compose=()
phase_name=contracts
run_common=1
case "$suite" in
  oss-policy-anubis|oss-policy-native|oss-policy-runtime)
    run_common=0
    phase_name=public-entry-images
    ;;
esac
fixture_mode=${CI_WEB_FIXTURE_MODE:-local}
build_fixture=$run_common
case "$fixture_mode" in
  local) ;;
  produce)
    [[ "$suite" == oss-policy-common ]]
    build_fixture=1
    run_common=0
    phase_name=python-images
    ;;
  consume)
    build_fixture=0
    if [[ "$suite" != oss-policy-common ]]; then run_common=0; fi
    phase_name=fixture-load
    case "$suite" in
      oss-policy-anubis) public_entry="$public_entry and not oss_policy_move_native" ;;
      oss-policy-native) public_entry="$public_entry or oss_policy_move_native" ;;
      oss-policy-runtime) public_entry="$public_entry and not oss_policy_move_gateway" ;;
      oss-gateway-a) public_entry="$public_entry or oss_policy_move_gateway" ;;
    esac
    ;;
  *) echo 'Invalid website fixture mode.' >&2; exit 64 ;;
esac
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
session_unittest() {
  "${session_engine[@]}" run --pull never --rm --name "$session_project-test" --network "${session_project}_private" \
    --read-only --cap-drop ALL --security-opt no-new-privileges \
    --tmpfs "/tmp:rw,nosuid,nodev,noexec,size=1m,mode=1777" \
    --user "$(id -u):$(id -g)" -e NVIDIA_VISIBLE_DEVICES=void \
    -e DEPOSITAR_TEST_SESSION_REDIS_HOST=session-redis \
    -e DEPOSITAR_TEST_SESSION_REDIS_PASSWORD_FILE=/run/secrets/session_redis_password \
    --mount "type=bind,src=$session_fixture/sessions/password,dst=/run/secrets/session_redis_password,readonly" \
    --mount "type=bind,src=$project_dir/search,dst=/app/search,readonly" \
    "$@"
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
browser_image='mcr.microsoft.com/playwright:v1.66.0-noble@sha256:34fd38488e4367bb217f88795119f8f07eb2822ee8684d7f24d3430945319bbe'
if [[ "$fixture_mode" == consume ]]; then
  if [[ "$suite" == browser ]]; then
    python3 -B scripts/ci/registry.py background-pull "$browser_image" &
    browser_pull_pid=$!
  fi
  bash scripts/ci/web-fixture.sh load "$suite"
  case "$suite" in
    oss-policy-common) begin_phase contracts ;;
    browser) ;;
    *) begin_phase public-entry-images ;;
  esac
fi
if (( run_common )); then
  python3 -m pytest -v --durations=25 tests/test_search_web_deploy.py -m web_contract
  python3 -m scripts.ci.web_fixture_config | python3 -m scripts.validate_search_web
  begin_phase python-images
fi
if (( build_fixture )); then
  python3 -B scripts/ci/registry.py build --target tests -f deploy/docker/api/Dockerfile -t depositar-search-api:ci .
  python3 -B scripts/ci/registry.py build -f deploy/docker/api/Dockerfile -t depositar-search-conversation:ci .
  bash scripts/ci/runtime-imports.sh depositar-search-conversation:ci conversation
fi
if (( run_common )); then
  begin_phase python-unit
  docker run --rm --network none --user "$(id -u):$(id -g)" --workdir /app \
    --mount "type=bind,src=$project_dir/search/tests,dst=/app/search/tests,readonly" \
    --mount "type=bind,src=$project_dir/search/web,dst=/app/search/web,readonly" \
    --mount "type=bind,src=$project_dir/search/trace,dst=/app/search/trace,readonly" \
    --mount "type=bind,src=$project_dir/search/operations/shared/private_io.py,dst=/app/search/operations/shared/private_io.py,readonly" \
    --mount "type=bind,src=$project_dir/search/catalog/build,dst=/app/search/catalog/build,readonly" \
    --mount "type=bind,src=$project_dir/conftest.py,dst=/app/conftest.py,readonly" \
    --mount "type=bind,src=$project_dir/pyproject.toml,dst=/app/pyproject.toml,readonly" \
    depositar-search-api:ci python -m pytest -v --durations=25 search/tests \
    --ignore=search/tests/test_shared_sessions.py -m web_common
  docker run --rm --network none --user "$(id -u):$(id -g)" --workdir /repo \
    --mount "type=bind,src=$project_dir,dst=/repo,readonly" \
    depositar-search-api:ci python -m pytest -v --durations=25 tests/unit/trace
  begin_phase python-style
  for action in check format; do
    options=(--config ruff.toml --no-cache)
    if [[ "$action" == format ]]; then options+=(--check); fi
    docker run --rm --network none --user "$(id -u):$(id -g)" --workdir /app \
      --mount "type=bind,src=$project_dir/ruff.toml,dst=/app/ruff.toml,readonly" \
      --mount "type=bind,src=$project_dir/search,dst=/app/search,readonly" \
      depositar-search-api:ci ruff "$action" "${options[@]}" search/web search/trace search/api/conversation/app.py \
        search/api/conversation/{catalog_edits,choice_grounding,condition_edits,file_edits,file_grounding,planner_models,planner_schema,public_replies,turn_replies,wire_types}.py search/api/conversation/engine.py search/api/conversation/worker.py \
        search/api/conversation/commit.py search/api/conversation/check \
        search/api/conversation/notices.py \
        search/api/conversation/{calendar,calendar_cache,calendar_eras,calendar_masking,calendar_ranges,civil_dates}.py \
        search/api/conversation/time.py search/tests/test_conversation_time.py \
        search/operations/deployment/frontend/access.py \
        search/tests/test_conversation_{calendar_commit,calendar_text,calendar_turns,catalog,choices,condition_edits,cues,file_grounding}.py \
        search/tests/{conversation_test_support,test_search_web,test_search_web_identity,web_fixture,test_conversation_{http_endpoints,overview_handoff,places,planner,planner_schema,replay,time_turns,topic_turns,translation,turn_replies}}.py
  done
  for action in check format; do
    options=(--config ruff.toml --no-cache)
    if [[ "$action" == format ]]; then options+=(--check); fi
    docker run --rm --network none --user "$(id -u):$(id -g)" --workdir /app \
      --mount "type=bind,src=$project_dir/ruff.toml,dst=/app/ruff.toml,readonly" \
      --mount "type=bind,src=$project_dir/scripts,dst=/app/scripts,readonly" \
      --mount "type=bind,src=$project_dir/tests,dst=/app/tests,readonly" \
      depositar-search-api:ci ruff "$action" "${options[@]}" scripts/validate_search_web.py scripts/ci/web_fixture_config.py \
        tests/test_search_web_deploy.py tests/integration/test_intranet_web_runtime.py
  done
  begin_phase npm
fi
if [[ "$fixture_mode" == produce ]]; then begin_phase npm; fi
node_image='mirror.gcr.io/library/node:24.24.0-bookworm-slim@sha256:115c0283a4266dd3efe6c0cd3841738842d8fd66fb8b4fd2eebbaee2ff7d27b8'
if (( build_fixture || run_common )) || [[ "$suite" == browser && -n "${CI_WEB_VISUAL_BASE:-}" ]]; then
  npm_cache_dir="${CI_NPM_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/depositar-ai/npm}"
  [[ "$npm_cache_dir" == /* && "$npm_cache_dir" != *,* && \
    "$npm_cache_dir" != *$'\n'* && "$npm_cache_dir" != *$'\r'* ]] || {
    echo 'Error: npm cache must be an absolute path without commas or line breaks' >&2
    exit 1
  }
  mkdir -p -- "$npm_cache_dir"
  python3 -B scripts/ci/registry.py pull "$node_image"
fi
if (( build_fixture )); then
  docker run --rm --pull never --user "$(id -u):$(id -g)" -e npm_config_cache=/tmp/npm \
    --mount "type=bind,src=$npm_cache_dir,dst=/tmp/npm" \
    --mount "type=bind,src=$project_dir/web,dst=/web" --workdir /web "$node_image" \
    npm ci --ignore-scripts --no-audit --no-fund --prefer-offline
fi
if (( run_common )); then
  docker run --rm --network none --pull never --user "$(id -u):$(id -g)" \
    --mount "type=bind,src=$project_dir/web,dst=/web,readonly" --workdir /web "$node_image" \
    npm run format:check
  docker run --rm --network none --pull never --user "$(id -u):$(id -g)" \
    --mount "type=bind,src=$project_dir/web,dst=/web,readonly" --workdir /web "$node_image" \
    npm run lint
  bash scripts/ci/check-browser-contract.sh "$project_dir" "$node_image"
fi
if (( build_fixture )); then
  begin_phase web-image
  ci_source_revision="$(git rev-parse HEAD)"
  python3 -B scripts/ci/registry.py build --build-arg "SOURCE_REVISION=$ci_source_revision" \
    -f deploy/docker/web/Dockerfile -t depositar-search-web:ci .
  python3 -B scripts/ci/registry.py build --build-arg "SOURCE_REVISION=$ci_source_revision" \
    -f deploy/docker/web-nginx/Dockerfile -t depositar-search-web-nginx:ci .
  bash scripts/ci/runtime-imports.sh depositar-search-web:ci web
fi
if [[ "$fixture_mode" == produce ]]; then
  exit 0
fi
if [[ "$suite" == all || "$suite" == oss || "$suite" == oss-policy || "$suite" == oss-policy-common ]]; then
  begin_phase intranet-entry-runtime
  DEPOSITAR_TEST_INTRANET_WEB_RUNTIME=1 \
    python3 -m pytest -v --durations=25 tests/integration -m web_intranet
fi
if [[ "$suite" == all || ( "$suite" == browser && "$fixture_mode" == local ) ]]; then
  # Start the bounded image check and download while other fixtures run.
  python3 -B scripts/ci/registry.py background-pull "$browser_image" &
  browser_pull_pid=$!
fi
if [[ "$suite" != browser && "$suite" != oss-policy-common ]]; then
  # Exercise actual OSS authentication/counters with a disposable HTTPS identity
  # provider and a deterministic CPU upstream. No production service or GPU is used.
  if (( run_common )); then
    begin_phase public-entry-images
  fi
  if [[ "${DEPOSITAR_TEST_ANUBIS_BROWSER_PULL_POLICY:-}" == never ]]; then
    if [[ -z "$browser_pull_pid" ]]; then
      python3 -B scripts/ci/registry.py background-pull "$browser_image" &
      browser_pull_pid=$!
    fi
  fi
  DEPOSITAR_WEB_CI_SUITE="$suite" python3 -B -m scripts.ci.web_images
  if [[ "${DEPOSITAR_TEST_ANUBIS_BROWSER_PULL_POLICY:-}" == never ]]; then
    wait_for_browser_image
  fi
  begin_phase public-entry-runtime
  DEPOSITAR_TEST_ANUBIS_BROWSER_IMAGE="$browser_image" \
  DEPOSITAR_TEST_PUBLIC_ENTRY_RUNTIME=1 DEPOSITAR_TEST_ANTIBOT_RUNTIME=1 DEPOSITAR_TEST_GPU_LOCAL_VOLUME_RUNTIME=1 \
    python3 -m pytest -v --durations=25 tests/integration -m "$public_entry"
fi
if [[ "$suite" == all || ( "$suite" == browser && "$fixture_mode" == local ) ||
      ( "$suite" == oss-policy-common && "$fixture_mode" == consume ) ]]; then
  begin_phase shared-sessions
  session_fixture="$(mktemp -d "${TMPDIR:-/tmp}/depositar-codex-sessions-ci.XXXXXX")"
  session_project="depositar-codex-sessions-ci-$$-${session_fixture##*.}"
  session_project=${session_project,,}
  session_engine=(env -u DOCKER_CONTEXT -u DOCKER_HOST docker
    --host unix:///var/run/docker.sock --config "$session_fixture/docker-client")
  store_compose=("${session_engine[@]}" compose --env-file /dev/null -f "$session_fixture/compose.json")
  python3 -B -m scripts.ci.web_sessions "$session_fixture" "$session_project"
  "${store_compose[@]}" up --detach --no-recreate --no-build --pull never --wait --wait-timeout 60
  session_unittest depositar-search-web:ci python -m unittest search.tests.test_shared_sessions -v
  mkdir -m 700 "$session_fixture/checkpoint"
  checkpoint_options=(
    -e DEPOSITAR_TEST_SESSION_RESTART_FILE=/checkpoint/token
    --mount "type=bind,src=$session_fixture/checkpoint,dst=/checkpoint"
  )
  restart_tests=search.tests.test_shared_sessions.SharedSessionsTests
  session_unittest "${checkpoint_options[@]}" depositar-search-web:ci \
    python -m unittest "$restart_tests.test_write_restart_checkpoint" -v
  "${store_compose[@]}" restart --timeout 10 session-redis
  "${store_compose[@]}" up --detach --no-recreate --no-build --pull never --wait --wait-timeout 60
  session_unittest "${checkpoint_options[@]}" depositar-search-web:ci \
    python -m unittest "$restart_tests.test_read_restart_checkpoint" -v
  begin_phase gateway-bootstrap
  bootstrap_image_id="$(docker image inspect --format '{{.Id}}' depositar-search-web-nginx:ci)"
  DEPOSITAR_TEST_GATEWAY_IMAGE="$bootstrap_image_id" \
    python3 -B -m pytest -v --durations=25 \
      tests/unit/deployment/gateway/test_activation.py::NativeBootstrapTests
fi
if [[ "$suite" == all || "$suite" == browser ]]; then
  run_browser_fixture "$ci_name" "$project_dir" "$browser_image" "$fixture_mode" "$node_image" "${npm_cache_dir:-}"
fi
case "$suite" in
  all) echo 'Website unit/contract, build, OSS, native bootstrap and real HTTP browser checks passed.' ;;
  oss) echo 'Website unit/contract, build and OSS runtime checks passed.' ;;
  oss-policy) echo 'Website unit/contract, build and OSS policy runtime checks passed.' ;;
  oss-policy-common) echo 'Website common checks and intranet runtime checks passed.' ;;
  oss-policy-anubis) echo 'OSS Anubis policy runtime checks passed.' ;;
  oss-policy-native) echo 'OSS native public gateway runtime checks passed.' ;;
  oss-policy-runtime) echo 'OSS public-entry policy runtime checks passed.' ;;
  oss-gateway) echo 'Website unit/contract, build and OSS gateway runtime checks passed.' ;;
  oss-gateway-a) echo 'Website common checks and OSS gateway shard A runtime checks passed.' ;;
  oss-gateway-b) echo 'Website common checks and OSS gateway shard B runtime checks passed.' ;;
  browser) echo 'Website unit/contract, build, native bootstrap and real HTTP browser checks passed.' ;;
esac
