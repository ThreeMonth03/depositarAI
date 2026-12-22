#!/usr/bin/env bash
# Run the website session suite and its persistence checkpoints.

session_unittest() {
  local project_dir=$1
  shift
  "${session_engine[@]}" run --pull never --rm --name "$session_project-test" --network "${session_project}_private" \
    --read-only --cap-drop ALL --security-opt no-new-privileges \
    --tmpfs "/tmp:rw,nosuid,nodev,noexec,size=1m,mode=1777" \
    --user "$(id -u):$(id -g)" -e NVIDIA_VISIBLE_DEVICES=void \
    -e DEPOSITAR_TEST_SESSION_REDIS_HOST=session-redis \
    -e DEPOSITAR_TEST_SESSION_REDIS_PASSWORD_FILE=/run/secrets/session_redis_password \
    --mount "type=bind,src=$session_fixture/sessions/password,dst=/run/secrets/session_redis_password,readonly" \
    --mount "type=bind,src=$project_dir/scripts/ci/unittest_proof.py,dst=/app/unittest_proof.py,readonly" \
    --mount "type=bind,src=$project_dir/tests,dst=/app/tests,readonly" \
    --mount "type=bind,src=$project_dir/search,dst=/app/search,readonly" \
    "$@"
}

run_shared_sessions() {
  local project_dir=$1
  local -a checkpoint_options
  session_fixture="$(mktemp -d "${TMPDIR:-/tmp}/depositar-codex-sessions-ci.XXXXXX")"
  session_project="depositar-codex-sessions-ci-$$-${session_fixture##*.}"
  session_project=${session_project,,}
  session_engine=(env -u DOCKER_CONTEXT -u DOCKER_HOST docker
    --host unix:///var/run/docker.sock --config "$session_fixture/docker-client")
  store_compose=("${session_engine[@]}" compose --env-file /dev/null -f "$session_fixture/compose.json")
  python3 -B -m scripts.ci.web_sessions "$session_fixture" "$session_project"
  "${store_compose[@]}" up --detach --no-recreate --no-build --pull never --wait --wait-timeout 60
  session_unittest "$project_dir" depositar-search-web:ci python -B /app/unittest_proof.py shared-sessions tests.website_backend.test_shared_sessions -v
  mkdir -m 700 "$session_fixture/checkpoint"
  checkpoint_options=(
    -e DEPOSITAR_TEST_SESSION_RESTART_FILE=/checkpoint/token
    --mount "type=bind,src=$session_fixture/checkpoint,dst=/checkpoint"
  )
  session_unittest "$project_dir" "${checkpoint_options[@]}" depositar-search-web:ci \
    python -B /app/unittest_proof.py session-checkpoint-write \
    tests.website_backend.test_shared_sessions.SharedSessionsTests.test_write_restart_checkpoint -v
  "${store_compose[@]}" restart --timeout 10 session-redis
  "${store_compose[@]}" up --detach --no-recreate --no-build --pull never --wait --wait-timeout 60
  session_unittest "$project_dir" "${checkpoint_options[@]}" depositar-search-web:ci \
    python -B /app/unittest_proof.py session-checkpoint-read \
    tests.website_backend.test_shared_sessions.SharedSessionsTests.test_read_restart_checkpoint -v
}
