#!/usr/bin/env bash
# Sourced by test-search-web.sh to share phase timing and cleanup state.

run_browser_fixture() {
  local ci_name=$1 project_dir=$2 browser_image=$3 gid
  gid=$(id -g)
  begin_phase browser-fixture
  browser_fixture_started=1
  docker network create --internal "$ci_name" > /dev/null
  local common=(--network "$ci_name" --read-only --cap-drop ALL --security-opt no-new-privileges
    --user "$UID:$gid" --memory 512m --pids-limit 96 --tmpfs "/tmp:rw,nosuid,nodev,size=32m,mode=1777")
  docker run -d --name "$ci_name-gpu" --network-alias conversation-api "${common[@]}" \
    -e DEPOSITAR_APP_EVENTS=0 \
    --mount "type=bind,src=$project_dir/tests,dst=/app/tests,readonly" \
    --mount "type=bind,src=$project_dir/src/depositarai,dst=/app/depositarai,readonly" \
    depositar-search-api-tests:ci python -m uvicorn tests.support.web_fixture:conversation --factory \
    --host 0.0.0.0 --port 8000 --no-access-log > /dev/null
  docker run -d --name "$ci_name-web" --network-alias web "${common[@]}" \
    -e DEPOSITAR_APP_EVENTS=0 \
    -e WEB_SHARED_SEARCHES_ROOT=/tmp/trace-fixture -e WEB_TRACE_TTL_SECONDS=259200 \
    --mount "type=bind,src=$project_dir/tests,dst=/app/tests,readonly" \
    --mount "type=bind,src=$project_dir/src/depositarai,dst=/app/depositarai,readonly" \
    depositar-search-web:ci python -m uvicorn tests.support.web_fixture:website --factory \
    --host 0.0.0.0 --port 8000 --no-access-log > /dev/null
  docker run -d --name "$ci_name-nginx" "${common[@]}" \
    depositar-search-web-nginx:ci > /dev/null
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
  begin_phase browser
  docker run --rm --pull never --network "container:$ci_name-nginx" --ipc=private --shm-size=256m \
    --cap-drop ALL --security-opt no-new-privileges --user "$UID:$gid" \
    --cpus 2 --memory 2g --pids-limit 256 -e HOME=/tmp/browser-home -e NVIDIA_VISIBLE_DEVICES=void \
    --mount "type=bind,src=$project_dir/web,dst=/web" --workdir /web \
    "$browser_image" npm test
}

remove_browser_containers() {
  local ci_name=$1
  if [[ "$browser_fixture_started" == 1 ]]; then
    # A partial fixture can have a network but no containers.
    docker rm --force "$ci_name-gpu" "$ci_name-web" "$ci_name-nginx" \
      > /dev/null || ((status |= 1))
    docker network rm --force "$ci_name" > /dev/null || ((status |= 1))
  fi
}
