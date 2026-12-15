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
anubis_module=tests.integration.public_entry.test_anubis_identity
oss_policy_edge_modules=(
  tests.integration.public_entry.test_identity_adapter
  tests.integration.public_entry.test_challenge_edge
  tests.integration.public_entry.test_first_hop_budget
)
oss_policy_quota_modules=(
  tests.integration.public_entry.test_quota_refund
  tests.integration.public_entry.test_antibot_runtime
  tests.integration.public_entry.test_runtime
  tests.integration.test_gpu_local_volume
)
oss_policy_modules=(
  "${oss_policy_edge_modules[@]}" "$anubis_module" "${oss_policy_quota_modules[@]}"
)
oss_policy_anubis_targets=(
  "$anubis_module.NativePublicKeepaliveTests"
  "$anubis_module.NativePublicTraceTests"
  "$anubis_module.OfficeAbuseTests"
  "$anubis_module.OfficeRollbackAuditTests"
  "$anubis_module.RealAnubisIdentityTests"
  "$anubis_module.SSHReverseOfficeEdgeTests"
  tests.integration.public_entry.test_first_hop_budget
  tests.integration.public_entry.test_antibot_runtime
)
oss_gateway_a_modules=(
  tests.integration.public_entry.test_antibot_gateway
  tests.integration.public_entry.test_storage_failures
)
oss_gateway_b_modules=(
  tests.integration.public_entry.test_identity_gateway
  tests.integration.public_entry.test_updates
)
oss_gateway_modules=("${oss_gateway_a_modules[@]}" "${oss_gateway_b_modules[@]}")
case "$suite" in
  oss-policy) oss_modules=("${oss_policy_modules[@]}") ;;
  oss-policy-anubis) oss_modules=("${oss_policy_anubis_targets[@]}") ;;
  oss-policy-native) oss_modules=("$anubis_module.NativePublicGatewayTests") ;;
  oss-policy-runtime)
    oss_modules=(
      tests.integration.public_entry.test_identity_adapter
      tests.integration.public_entry.test_challenge_edge
      tests.integration.public_entry.test_quota_refund
      tests.integration.public_entry.test_runtime
      tests.integration.test_gpu_local_volume
      "$anubis_module.NativePublicGatewaySwitchTests"
    )
    ;;
  oss-gateway) oss_modules=("${oss_gateway_modules[@]}") ;;
  oss-gateway-a) oss_modules=("${oss_gateway_a_modules[@]}") ;;
  oss-gateway-b) oss_modules=("${oss_gateway_b_modules[@]}") ;;
  *) oss_modules=("${oss_policy_modules[@]}" "${oss_gateway_modules[@]}") ;;
esac
project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$project_dir"
ci_name="depositar-web-ci-$$"
browser_fixture_started=0
browser_pull_pid=''
browser_baseline=''
session_fixture=''
phase_name=contracts
run_common=1
case "$suite" in
  oss-policy-anubis|oss-policy-native|oss-policy-runtime)
    run_common=0
    phase_name=public-entry-images
    ;;
esac
phase_started=$SECONDS
ci_started=$SECONDS
begin_phase() {
  printf 'CI_PHASE phase=%s seconds=%s exit=0\n' "$phase_name" "$((SECONDS - phase_started))"
  phase_name="$1"
  phase_started=$SECONDS
}
session_unittest() {
  docker run --rm --name "$session_project-test" --network "${session_project}_private" \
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
  if [[ "$browser_fixture_started" == 1 ]]; then
    docker rm --force "$ci_name-gpu" "$ci_name-web" "$ci_name-nginx" >/dev/null 2>&1 || true
    docker network rm "$ci_name" >/dev/null 2>&1 || true
  fi
  if [[ -n "$session_fixture" ]]; then
    if [[ -f "$session_fixture/sessions/compose.json" ]]; then
      docker compose --env-file /dev/null \
        -f "$session_fixture/sessions/compose.json" down --timeout 5 || status=1
    fi
    rm -rf -- "$session_fixture"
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
unittest_timing=()
if python3 -c '
import sys
supported = sys.version_info >= (3, 12)
print("CI_TIMING interpreter=host python=%s durations=%s shared_fixtures=unknown residual=unknown" % (
    ".".join(map(str, sys.version_info[:3])), "25" if supported else "unavailable"))
raise SystemExit(0 if supported else 1)
'; then
  unittest_timing=(--durations 25)
fi
browser_image='mcr.microsoft.com/playwright:v1.63.0-noble@sha256:eff16c30e6f3f4af0a03fa4b706120d5e9b0891c344a27d64559aff5900a4a27'
if (( run_common )); then
  python3 -m unittest "${unittest_timing[@]}" tests.test_search_web_deploy -v
  docker compose --env-file deploy/env/.env.search-web.example -f deploy/compose/compose.search-web.yaml \
    config --format json | python3 scripts/validate_search_web.py
  begin_phase python-images
  python3 -B scripts/ci/registry.py build --target tests -f deploy/docker/api/Dockerfile -t depositar-search-api:ci .
  python3 -B scripts/ci/registry.py build -f deploy/docker/api/Dockerfile -t depositar-search-conversation:ci .
  begin_phase python-unit
  bash scripts/ci/runtime-imports.sh depositar-search-conversation:ci conversation
  docker run --rm --network none --user "$(id -u):$(id -g)" --workdir /app \
    --mount "type=bind,src=$project_dir/search/tests,dst=/app/search/tests,readonly" \
    --mount "type=bind,src=$project_dir/search/web,dst=/app/search/web,readonly" \
    --mount "type=bind,src=$project_dir/web/src/search/public-fields.json,dst=/app/web/src/search/public-fields.json,readonly" \
    --mount "type=bind,src=$project_dir/search/trace,dst=/app/search/trace,readonly" \
    --mount "type=bind,src=$project_dir/search/operations/shared/private_io.py,dst=/app/search/operations/shared/private_io.py,readonly" \
    --mount "type=bind,src=$project_dir/search/catalog/build,dst=/app/search/catalog/build,readonly" \
    depositar-search-api:ci python -m unittest --durations 25 search.tests.test_http_application search.tests.test_conversation search.tests.test_conversation_calendar search.tests.test_conversation_time search.tests.test_conversation_decisions search.tests.test_search_web search.tests.test_search_web_trace search.tests.test_search_web_identity search.tests.test_web_overview search.tests.test_local_backend -v
  docker run --rm --network none --user "$(id -u):$(id -g)" --workdir /repo \
    --mount "type=bind,src=$project_dir,dst=/repo,readonly" \
    depositar-search-api:ci python -m unittest --durations 25 \
    tests.unit.trace.test_store tests.unit.trace.test_worker \
    tests.unit.trace.test_quality tests.unit.trace.test_cli \
    tests.unit.trace.test_contract -v
  begin_phase python-style
  for action in check format; do
    options=(--no-cache)
    if [[ "$action" == format ]]; then options+=(--check); fi
    docker run --rm --network none --user "$(id -u):$(id -g)" --workdir /app \
      --mount "type=bind,src=$project_dir/ruff.toml,dst=/app/ruff.toml,readonly" \
      --mount "type=bind,src=$project_dir/search,dst=/app/search,readonly" \
      depositar-search-api:ci ruff "$action" "${options[@]}" search/web search/trace search/api/conversation/app.py \
        search/api/conversation/contract.py search/api/conversation/engine.py search/api/conversation/worker.py \
        search/api/conversation/condition_state.py search/api/conversation/decision_evidence.py \
        search/api/conversation/notices.py \
        search/api/conversation/calendar.py search/tests/test_conversation_calendar.py \
        search/api/conversation/time.py search/tests/test_conversation_time.py \
        search/operations/deployment/frontend/access.py \
        search/tests/test_conversation.py search/tests/test_search_web.py search/tests/test_search_web_identity.py search/tests/web_fixture.py
  done
  for action in check format; do
    options=(--no-cache)
    if [[ "$action" == format ]]; then options+=(--check); fi
    docker run --rm --network none --user "$(id -u):$(id -g)" --workdir /app \
      --mount "type=bind,src=$project_dir/ruff.toml,dst=/app/ruff.toml,readonly" \
      --mount "type=bind,src=$project_dir/scripts,dst=/app/scripts,readonly" \
      --mount "type=bind,src=$project_dir/tests,dst=/app/tests,readonly" \
      depositar-search-api:ci ruff "$action" "${options[@]}" scripts/validate_search_web.py \
        tests/test_search_web_deploy.py tests/integration/test_intranet_web_runtime.py
  done
  begin_phase npm
  node_image='mirror.gcr.io/library/node:24.24.0-bookworm-slim@sha256:115c0283a4266dd3efe6c0cd3841738842d8fd66fb8b4fd2eebbaee2ff7d27b8'
  npm_cache_dir="${CI_NPM_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/depositar-ai/npm}"
  [[ "$npm_cache_dir" == /* && "$npm_cache_dir" != *,* && \
    "$npm_cache_dir" != *$'\n'* && "$npm_cache_dir" != *$'\r'* ]] || {
    echo 'Error: npm cache must be an absolute path without commas or line breaks' >&2
    exit 1
  }
  mkdir -p -- "$npm_cache_dir"
  python3 -B scripts/ci/registry.py pull "$node_image"
  docker run --rm --pull never --user "$(id -u):$(id -g)" -e npm_config_cache=/tmp/npm \
    --mount "type=bind,src=$npm_cache_dir,dst=/tmp/npm" \
    --mount "type=bind,src=$project_dir/web,dst=/web" --workdir /web "$node_image" \
    npm ci --ignore-scripts --no-audit --no-fund --prefer-offline
  docker run --rm --network none --pull never --user "$(id -u):$(id -g)" \
    --mount "type=bind,src=$project_dir/web,dst=/web,readonly" --workdir /web "$node_image" \
    npm run format:check
  docker run --rm --network none --pull never --user "$(id -u):$(id -g)" \
    --mount "type=bind,src=$project_dir/web,dst=/web,readonly" --workdir /web "$node_image" \
    npm run lint
  begin_phase web-image
  ci_source_revision="$(git rev-parse HEAD)"
  python3 -B scripts/ci/registry.py build --build-arg "SOURCE_REVISION=$ci_source_revision" \
    -f deploy/docker/web/Dockerfile -t depositar-search-web:ci .
  python3 -B scripts/ci/registry.py build --build-arg "SOURCE_REVISION=$ci_source_revision" \
    -f deploy/docker/web-nginx/Dockerfile -t depositar-search-web-nginx:ci .
  bash scripts/ci/runtime-imports.sh depositar-search-web:ci web
  if [[ "$suite" == all || "$suite" == oss || "$suite" == oss-policy || "$suite" == oss-policy-common ]]; then
    begin_phase intranet-entry-runtime
    DEPOSITAR_TEST_INTRANET_WEB_RUNTIME=1 \
      python3 -m unittest "${unittest_timing[@]}" tests.integration.test_intranet_web_runtime -v
  fi
fi
if [[ "$suite" == all || "$suite" == browser ]]; then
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
  DEPOSITAR_WEB_CI_SUITE="$suite" python3 -B - <<'PY'
import os

from scripts.ci.registry import pull_images
from search.operations.deployment.public_entry.profile import APISIX_IMAGE, REDIS_IMAGE
from search.operations.deployment.session_store import REDIS_IMAGE as SESSION_REDIS_IMAGE
from search.operations.deployment.source_bundle import NGINX_BASE
from search.operations.deployment.public_entry.antibot import ANUBIS_IMAGE
from tests.integration.public_entry.test_anubis_identity import OLD_ANUBIS_IMAGE, PROBE_IMAGE

images = (APISIX_IMAGE, REDIS_IMAGE, SESSION_REDIS_IMAGE, NGINX_BASE, ANUBIS_IMAGE, PROBE_IMAGE)
if os.environ["DEPOSITAR_WEB_CI_SUITE"] in {"all", "oss", "oss-policy", "oss-policy-anubis"}:
    images += (OLD_ANUBIS_IMAGE,)
raise SystemExit(pull_images(images))
PY
  if [[ "${DEPOSITAR_TEST_ANUBIS_BROWSER_PULL_POLICY:-}" == never ]]; then
    # Fetch the verified browser image outside the Chromium fixture budget.
    python3 -B scripts/ci/registry.py pull "$browser_image"
  fi
  begin_phase public-entry-runtime
  DEPOSITAR_TEST_ANUBIS_BROWSER_IMAGE="$browser_image" \
  DEPOSITAR_TEST_PUBLIC_ENTRY_RUNTIME=1 DEPOSITAR_TEST_ANTIBOT_RUNTIME=1 DEPOSITAR_TEST_GPU_LOCAL_VOLUME_RUNTIME=1 \
    python3 -m unittest "${unittest_timing[@]}" "${oss_modules[@]}" -v
fi
session_fixture_command() {
  python3 -B - "$session_fixture" "$session_project" "$1" <<'SESSION_FIXTURE'
from functools import partial
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

from scripts.ci.registry import pull_images
from search.operations.deployment import runtime_docker, session_store, session_transition
from search.operations.shared import private_io

root = Path(sys.argv[1])
project, action = sys.argv[2:]
# CI runners may lack a login runtime directory. Keep the same owner, mode
# and daemon checks in the fixture's protected directory.
session_store.LOCK_ROOT = root / "runtime"
client = root / "docker-client"
if action == "setup":
    session_store.LOCK_ROOT.mkdir(mode=0o700)
    (session_store.LOCK_ROOT / str(os.geteuid())).mkdir(mode=0o700)
    client.mkdir(mode=0o700)
docker = runtime_docker.Docker(client, None)
fd = private_io.open_directory(root)
try:
    store = SimpleNamespace(root=root, fd=fd)
    if action == "setup":
        status = pull_images(
            session_transition.PINS,
            docker_command=docker.prefix,
            environment=docker.environment,
        )
        if status:
            raise SystemExit(status)
        old = session_store.PREVIOUS_REDIS_IMAGE
        with patch.object(session_store, "_config", partial(session_store._config, image=old)), \
             patch.object(session_store, "REDIS_IMAGE", old):
            session_store.ensure(store, docker, project=project, pull_missing=False)
    else:
        options = dict(project=project, direction=action, revision="a" * 40)
        receipt = session_transition.transition(store, docker, **options)
        assert receipt["from"] != receipt["to"] == session_transition.TARGETS[action]
        assert receipt["original"]["network"] == receipt["identity"]["network"]
        assert receipt["original"]["container"] != receipt["identity"]["container"]
        assert session_transition.transition(store, docker, **options) == receipt
        if action == "upgrade":
            session_store.ensure(store, docker, project=project, pull_missing=False)
finally:
    os.close(fd)
SESSION_FIXTURE
}
session_checkpoint() {
  local checkpoint="$1" action="$2" transition="${3:-1}"
  session_unittest \
    -e DEPOSITAR_TEST_SESSION_RESTART_FILE="/checkpoint/$checkpoint" \
    -e DEPOSITAR_TEST_SESSION_TRANSITION="$transition" \
    --mount "type=bind,src=$session_fixture/checkpoint,dst=/checkpoint" \
    depositar-search-web:ci python -m unittest \
    "search.tests.test_shared_sessions.SharedSessionsTests.test_${action}_restart_checkpoint" -v
}
if [[ "$suite" == all || "$suite" == browser ]]; then
  begin_phase shared-sessions
  session_fixture="$(mktemp -d "${TMPDIR:-/tmp}/depositar-codex-sessions-ci.XXXXXX")"
  session_project="depositar-codex-sessions-ci-$$"
  session_fixture_command setup
  mkdir -m 700 "$session_fixture/checkpoint"
  session_fixture_command upgrade
  # Capacity tests need an empty store before any retained checkpoints.
  session_unittest depositar-search-web:ci python -m unittest search.tests.test_shared_sessions -v
  session_checkpoint routine-restart write 0
  store_compose=(docker compose --env-file /dev/null -f "$session_fixture/sessions/compose.json")
  "${store_compose[@]}" restart --timeout 10 session-redis
  "${store_compose[@]}" up --detach --no-recreate --no-build --pull never --wait --wait-timeout 60
  session_checkpoint routine-restart read 0
  session_fixture_command downgrade
  session_checkpoint incumbent write
  session_fixture_command upgrade
  session_checkpoint incumbent read
  session_checkpoint upgraded write
  session_fixture_command downgrade
  session_checkpoint incumbent read
  session_checkpoint upgraded read
  begin_phase gateway-bootstrap
  bootstrap_image_id="$(docker image inspect --format '{{.Id}}' depositar-search-web-nginx:ci)"
  DEPOSITAR_TEST_GATEWAY_IMAGE="$bootstrap_image_id" \
    python3 -B -m unittest "${unittest_timing[@]}" tests.unit.deployment.gateway.test_activation.NativeBootstrapTests -v
  begin_phase browser-fixture
  browser_fixture_started=1
  docker network create --internal "$ci_name" >/dev/null
  common=(--network "$ci_name" --read-only --cap-drop ALL --security-opt no-new-privileges
    --user "$(id -u):$(id -g)" --memory 512m --pids-limit 96 --tmpfs "/tmp:rw,nosuid,nodev,size=32m,mode=1777")
  docker run -d --name "$ci_name-gpu" --network-alias conversation-api "${common[@]}" \
    -e DEPOSITAR_APP_EVENTS=0 \
    --mount "type=bind,src=$project_dir/search,dst=/app/search,readonly" \
    depositar-search-api:ci python -m uvicorn search.tests.web_fixture:conversation --factory \
    --host 0.0.0.0 --port 8000 --no-access-log >/dev/null
  docker run -d --name "$ci_name-web" --network-alias web "${common[@]}" \
    -e DEPOSITAR_APP_EVENTS=0 \
    -e WEB_TRACE_ROOT=/tmp/trace-fixture -e WEB_TRACE_TTL_SECONDS=259200 \
    --mount "type=bind,src=$project_dir/search,dst=/app/search,readonly" \
    depositar-search-web:ci python -m uvicorn search.tests.web_fixture:website --factory \
    --host 0.0.0.0 --port 8000 --no-access-log >/dev/null
  docker run -d --name "$ci_name-nginx" "${common[@]}" \
    depositar-search-web-nginx:ci >/dev/null
  for attempt in {1..20}; do
    if docker exec "$ci_name-nginx" wget -q -O /dev/null http://conversation-api:8000/healthz &&
       docker exec "$ci_name-nginx" wget -q -O /dev/null http://127.0.0.1:8080/healthz; then
      break
    fi
    if [[ "$attempt" == 20 ]]; then
      docker logs "$ci_name-gpu"
      docker logs "$ci_name-web"
      docker logs "$ci_name-nginx"
      exit 1
    fi
    sleep 1
  done
  begin_phase browser-image-wait
  if [[ -n "$browser_pull_pid" ]]; then
    status=0
    wait "$browser_pull_pid" || status=$?
    browser_pull_pid=''
    if [[ "$status" != 0 ]]; then exit "$status"; fi
  fi
  visual_baseline=()
  if [[ -n "${CI_WEB_VISUAL_BASE:-}" ]]; then
    begin_phase browser-visual-base
    [[ "$CI_WEB_VISUAL_BASE" =~ ^[0-9a-f]{40}$ ]]
    browser_baseline="$(mktemp -d)"
    git archive "$CI_WEB_VISUAL_BASE" web | tar -x -C "$browser_baseline"
    docker run --rm --pull never --user "$(id -u):$(id -g)" \
      -e NVIDIA_VISIBLE_DEVICES=void -e npm_config_cache=/tmp/npm \
      --mount "type=bind,src=$npm_cache_dir,dst=/tmp/npm" \
      --mount "type=bind,src=$browser_baseline/web,dst=/web" --workdir /web \
      "$node_image" bash -ec 'npm ci --ignore-scripts --no-audit --no-fund --prefer-offline && npm run build'
    visual_baseline=(
      --mount "type=bind,src=$browser_baseline/web/dist,dst=/visual-base,readonly"
      -e DEPOSITAR_VISUAL_BASE_DIST=/visual-base
      -e DEPOSITAR_VISUAL_LEGACY_API_BASE=http://web:8000/_depositar_operator/
    )
  fi
  begin_phase browser
  docker run --rm --pull never --network "container:$ci_name-nginx" --ipc=private --shm-size=256m \
    --cap-drop ALL --security-opt no-new-privileges --user "$(id -u):$(id -g)" \
    --cpus 2 --memory 2g --pids-limit 256 -e HOME=/tmp/browser-home \
    -e DEPOSITAR_TEST_TRACE_RUNTIME=1 -e NVIDIA_VISIBLE_DEVICES=void \
    -e CI_WEB_BROWSER_WORKERS \
    "${visual_baseline[@]}" \
    --mount "type=bind,src=$project_dir/web,dst=/web" --workdir /web \
    "$browser_image" npm test
fi
case "$suite" in
  all) echo 'Website unit/contract, build, OSS, native bootstrap and real HTTP browser checks passed.' ;;
  oss) echo 'Website unit/contract, build and OSS runtime checks passed.' ;;
  oss-policy) echo 'Website unit/contract, build and OSS policy runtime checks passed.' ;;
  oss-policy-common) echo 'Website common checks, fixture image builds and intranet runtime checks passed.' ;;
  oss-policy-anubis) echo 'OSS Anubis policy runtime checks passed.' ;;
  oss-policy-native) echo 'OSS native public gateway runtime checks passed.' ;;
  oss-policy-runtime) echo 'OSS public-entry policy runtime checks passed.' ;;
  oss-gateway) echo 'Website unit/contract, build and OSS gateway runtime checks passed.' ;;
  oss-gateway-a) echo 'Website common checks and OSS gateway shard A runtime checks passed.' ;;
  oss-gateway-b) echo 'Website common checks and OSS gateway shard B runtime checks passed.' ;;
  browser) echo 'Website unit/contract, build, native bootstrap and real HTTP browser checks passed.' ;;
esac
