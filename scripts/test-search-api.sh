#!/usr/bin/env bash
set -euo pipefail
project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$project_dir"
build_cache=()
if [[ -n "${CI_API_BUILDER:-}" ]]; then
  build_cache=(--builder "$CI_API_BUILDER" --load)
  if [[ -f "${CI_API_LAYER_CACHE:-}/index.json" ]]; then
    build_cache+=(--cache-from "type=local,src=$CI_API_LAYER_CACHE")
  fi
fi
python3 -B scripts/ci/registry.py build "${build_cache[@]}" -f deploy/docker/api/Dockerfile -t depositar-search-conversation:ci .
bash scripts/ci/runtime-imports.sh depositar-search-conversation:ci conversation
production_paths=$(docker run --rm --runtime runc --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges --user "$(id -u):$(id -g)" \
  --cpus 2 --memory 2g --pids-limit 96 --entrypoint /usr/local/bin/python \
  depositar-search-conversation:ci -I -B -c '
import json
from pathlib import Path

print(json.dumps(sorted(
    str(path)
    for root in (Path("/app"), Path("/tmp"))
    for path in root.rglob("*")
    if path.is_symlink() or not path.is_dir()
)))
')
python3 -B -c '
import json
import sys

from search.operations.deployment.source_bundle import RECIPES

locks = {
    "search/api/requirements.lock": "/tmp/api.lock",
    "search/api/requirements-haystack.lock": "/tmp/haystack.lock",
}
expected = {
    locks.get(path, "/app/" + path)
    for path in RECIPES["conversation-api"]["inputs"]
}
actual = set(json.load(sys.stdin))
if actual != expected:
    raise SystemExit(
        f"production payload differs: missing={sorted(expected - actual)}, "
        f"extra={sorted(actual - expected)}"
    )
print(f"production payload matched: {len(actual)} paths")
' <<< "$production_paths"
docker run --rm --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges \
  --mount "type=bind,src=$project_dir/search/tests/test_runtime_tls_defaults.py,dst=/app/search/tests/test_runtime_tls_defaults.py,readonly" \
  depositar-search-conversation:ci python -B -m unittest -v search.tests.test_runtime_tls_defaults
python3 -B scripts/ci/registry.py build "${build_cache[@]}" --target tests -f deploy/docker/api/Dockerfile -t depositar-search-api:ci .
# Product roots cover new modules and tests without a parallel file list.
lint_roots=(search scripts tests deploy/docker)
for lint_action in check format; do
  lint_options=(--no-cache)
  if [[ "$lint_action" == format ]]; then lint_options+=(--check); fi
  docker run --rm --network none --user "$(id -u):$(id -g)" --workdir /source \
    --mount "type=bind,src=$project_dir,dst=/source,readonly" \
    depositar-search-api:ci ruff "$lint_action" "${lint_options[@]}" "${lint_roots[@]}"
done
docker run --rm --network none --user "$(id -u):$(id -g)" --workdir /source \
  --mount "type=bind,src=$project_dir,dst=/source,readonly" \
  depositar-search-api:ci python -m unittest -v --durations 25 \
    tests.unit.deployment.test_python_unused_gate \
    tests.unit.deployment.k3s.test_refresh \
    tests.unit.deployment.k3s.test_shadow_fixture \
    tests.unit.deployment.release.test_browser_contract
# Use the hosted archive when supplied and the local source tree otherwise.
staging_source="${CI_CATALOG_STAGING_SOURCE:-$project_dir}"
docker run --rm --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges --user "$(id -u):$(id -g)" --workdir /source \
  --tmpfs /tmp:rw,nosuid,nodev,size=64m,mode=1777 \
  --mount "type=bind,src=$staging_source,dst=/source,readonly" \
  -e CI_CATALOG_STAGING_REVISION \
  depositar-search-conversation:ci python -B -m unittest -v \
    tests.unit.catalog.test_existing_service
docker run --rm --network none --user "$(id -u):$(id -g)" --workdir /source \
  --mount "type=bind,src=$project_dir,dst=/source,readonly" \
  depositar-search-api:ci bash scripts/ci/python-unused.sh
docker run --rm --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges --user "$(id -u):$(id -g)" \
  --cpus 2 --memory 2g --pids-limit 96 \
  --tmpfs /tmp:rw,nosuid,nodev,size=32m,mode=1777 \
  --mount "type=bind,src=$project_dir/search/tests,dst=/app/search/tests,readonly" \
  --mount "type=bind,src=$project_dir/search/catalog/build,dst=/app/search/catalog/build,readonly" \
  --mount "type=bind,src=$project_dir/search/web,dst=/app/search/web,readonly" \
  --mount "type=bind,src=$project_dir/search/trace,dst=/app/search/trace,readonly" \
  --mount "type=bind,src=$project_dir/search/operations/shared/private_io.py,dst=/app/search/operations/shared/private_io.py,readonly" \
  --mount "type=bind,src=$project_dir/web/src/search/public-fields.json,dst=/app/web/src/search/public-fields.json,readonly" \
  depositar-search-api:ci python -m unittest --durations 25 \
    search.tests.test_http_application \
    search.tests.test_abuse_trace \
    search.tests.test_app_events \
    search.tests.test_catalog_followups \
    search.tests.test_conversation_extract \
    search.tests.test_conversation_check \
    search.tests.test_conversation_planning_rules \
    search.tests.test_conversation_boundary search.tests.test_retrieval \
    search.tests.test_degraded_search \
    search.tests.test_conversation_absent_model \
    search.tests.test_conversation_retrieval search.tests.test_model_transport \
    search.tests.test_search_first \
    search.tests.test_planning_transport \
    search.tests.test_local_backend search.tests.test_model_slots \
    search.tests.test_readiness \
    search.tests.test_pipeline search.tests.test_index \
    search.tests.test_overview -v
