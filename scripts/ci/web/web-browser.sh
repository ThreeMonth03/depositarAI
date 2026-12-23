#!/usr/bin/env bash
# Sourced by test-search-web.sh to share phase timing and cleanup state.

run_browser_fixture() {
  local ci_name=$1 project_dir=$2 browser_image=$3
  local node_image=$4 npm_cache_dir=$5 gid
  gid=$(id -g)
  begin_phase browser-fixture
  browser_fixture_started=1
  docker network create --internal "$ci_name" >/dev/null
  local common=(--network "$ci_name" --read-only --cap-drop ALL --security-opt no-new-privileges
    --user "$UID:$gid" --memory 512m --pids-limit 96 --tmpfs "/tmp:rw,nosuid,nodev,size=32m,mode=1777")
  docker run -d --name "$ci_name-gpu" --network-alias conversation-api "${common[@]}" \
    -e DEPOSITAR_APP_EVENTS=0 \
    --mount "type=bind,src=$project_dir/tests,dst=/app/tests,readonly" \
    --mount "type=bind,src=$project_dir/src/depositarai,dst=/app/depositarai,readonly" \
    depositar-search-api:ci python -m uvicorn tests.support.web_fixture:conversation --factory \
    --host 0.0.0.0 --port 8000 --no-access-log >/dev/null
  docker run -d --name "$ci_name-web" --network-alias web "${common[@]}" \
    -e DEPOSITAR_APP_EVENTS=0 \
    -e WEB_TRACE_ROOT=/tmp/trace-fixture -e WEB_TRACE_TTL_SECONDS=259200 \
    --mount "type=bind,src=$project_dir/tests,dst=/app/tests,readonly" \
    --mount "type=bind,src=$project_dir/src/depositarai,dst=/app/depositarai,readonly" \
    depositar-search-web:ci python -m uvicorn tests.support.web_fixture:website --factory \
    --host 0.0.0.0 --port 8000 --no-access-log >/dev/null
  docker run -d --name "$ci_name-nginx" "${common[@]}" \
    depositar-search-web-nginx:ci >/dev/null
  local attempt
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
  wait_for_browser_image
  local visual_baseline=()
  if [[ -n "${CI_WEB_VISUAL_BASE:-}" ]]; then
    begin_phase browser-visual-base
    [[ "$CI_WEB_VISUAL_BASE" =~ ^[0-9a-f]{40}$ ]]
    browser_baseline="$(mktemp -d)"
    git archive --output="$browser_baseline/web.tar" "$CI_WEB_VISUAL_BASE" web
    tar -xf "$browser_baseline/web.tar" -C "$browser_baseline"
    docker run --rm --pull never --user "$UID:$gid" \
      -e NVIDIA_VISIBLE_DEVICES=void -e npm_config_cache=/tmp/npm \
      --mount "type=bind,src=$npm_cache_dir,dst=/tmp/npm" \
      --mount "type=bind,src=$browser_baseline/web,dst=/web" --workdir /web \
      --mount "type=bind,src=$project_dir/scripts/ci/install/install-npm.sh,dst=/install-npm.sh,readonly" \
      "$node_image" bash -ec 'bash /install-npm.sh /web --prefer-offline && npm run build'
    visual_baseline=(
      --mount "type=bind,src=$browser_baseline/web/dist,dst=/visual-base,readonly"
      -e DEPOSITAR_VISUAL_BASE_DIST=/visual-base
    )
    if [[ ! -f "$browser_baseline/web/src/generated/public-schema.json" ]]; then
      visual_baseline+=(-e DEPOSITAR_VISUAL_BASE_LEGACY_REPLY=1)
    fi
  fi
  begin_phase browser
  local browser_cpus=2 browser_pids=256
  local browser_command=(npm test) browser_mount=()
  if [[ "${CI_WEB_BROWSER_WORKERS:-}" == 4 ]]; then
    browser_cpus=4
    browser_pids=512
    local browser_script=/browser-test-with-metrics.sh
    browser_mount=(--mount "type=bind,src=$project_dir/scripts/ci/web/browser-test-with-metrics.sh,dst=$browser_script,readonly")
    browser_command=(bash "$browser_script")
  fi
  docker run --rm --pull never --network "container:$ci_name-nginx" --ipc=private --shm-size=256m \
    --cap-drop ALL --security-opt no-new-privileges --user "$UID:$gid" \
    --cpus "$browser_cpus" --memory 2g --pids-limit "$browser_pids" -e HOME=/tmp/browser-home \
    -e DEPOSITAR_TEST_TRACE_RUNTIME=1 -e NVIDIA_VISIBLE_DEVICES=void \
    -e CI_WEB_BROWSER_WORKERS \
    "${visual_baseline[@]}" "${browser_mount[@]}" \
    --mount "type=bind,src=$project_dir/web,dst=/web" --workdir /web \
    "$browser_image" "${browser_command[@]}"
  python3 -I -B scripts/ci/web/playwright-summary.py
}

remove_browser_containers() {
  local ci_name=$1
  if [[ "$browser_fixture_started" == 1 ]] &&
    ! { docker rm --force "$ci_name-gpu" "$ci_name-web" "$ci_name-nginx" &&
      docker network rm --force "$ci_name"; } >/dev/null; then
    ((status |= 1)) # The caller's cleanup exits with this value.
  fi
}
