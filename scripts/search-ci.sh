#!/usr/bin/env bash
set -euo pipefail

phase=all
if [[ $# != 0 ]]; then
  if [[ $# != 2 || "$1" != --phase || ! "$2" =~ ^(all|host|host-core|host-contracts|host-runtime|api)$ ]]; then
    echo 'Usage: search-ci.sh [--phase {all|host|host-core|host-contracts|host-runtime|api}]' >&2
    exit 64
  fi
  phase="$2"
fi

project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$project_dir"

command -v python3 >/dev/null 2>&1 || {
  echo "Error: python3 is required" >&2
  exit 1
}
configure_unittest_timing() {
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
}

ci_contract_modules=(tests.test_search_ci_scope)
candidate_contract_modules=(tests.unit.deployment.candidate.test_policy)
if [[ "$phase" == host-contracts ]]; then
  configure_unittest_timing
  phase_started=$SECONDS
  python3 -S -B -m unittest -v "${unittest_timing[@]}" \
    "${ci_contract_modules[@]}" "${candidate_contract_modules[@]}"
  printf 'CI_PHASE phase=host-contracts seconds=%s exit=0\n' "$((SECONDS - phase_started))"
  exit
fi

command -v docker >/dev/null 2>&1 || {
  echo "Error: Docker with Compose v2 is required" >&2
  exit 1
}
docker compose version >/dev/null 2>&1 || {
  echo "Error: Docker Compose v2 is required" >&2
  exit 1
}

run_api_checks() {
  local phase_started=$SECONDS
  ./scripts/test-search-api.sh
  printf 'CI_PHASE phase=api seconds=%s exit=0\n' "$((SECONDS - phase_started))"
}

if [[ "$phase" == api ]]; then
  run_api_checks
  exit
fi

configure_unittest_timing

# Keep the Docker and deployment runtime modules in one hosted partition.
host_runtime_modules=(
  tests.unit.deployment.release.test_runtime
  tests.unit.deployment.gateway.test_runtime
  tests.unit.deployment.gateway.test_preparation
  tests.unit.deployment.gateway.test_activation
  tests.unit.deployment.gateway.test_switch
  tests.unit.deployment.gateway.test_recovery
  tests.unit.deployment.test_predecessor_rotation
  tests.unit.deployment.restart.test_epoch
  tests.unit.deployment.restart.test_successors
  tests.unit.deployment.restart.test_recovery
  tests.unit.deployment.release.test_host
  tests.unit.deployment.release.test_peer
  tests.unit.deployment.release.test_controller
  tests.unit.deployment.release.test_probe
  tests.unit.deployment.gateway.test_probe_script
  tests.unit.deployment.gateway.test_probe_runtime
  tests.unit.deployment.payload.test_package
  tests.unit.deployment.payload.test_restore
  tests.unit.deployment.payload.test_admission
  tests.unit.deployment.public_entry.test_profile
  tests.integration.public_entry.test_abuse_control
  tests.unit.deployment.public_entry.test_identity_adapter
  tests.unit.deployment.public_entry.test_antibot
  tests.unit.deployment.public_entry.test_fixture
  tests.unit.deployment.public_entry.test_antibot_updates
  tests.unit.deployment.public_entry.test_host
  tests.unit.deployment.public_entry.test_preflight
  tests.unit.deployment.public_entry.test_updates
  tests.unit.deployment.payload.test_collect
  tests.unit.operations.test_bounded_http
  tests.integration.test_product_compose
  tests.integration.test_product_network_pool
  tests.integration.test_model_cache
  tests.integration.test_model_volume
)
if [[ "$phase" == host-runtime ]]; then
  phase_started=$SECONDS
  python3 -m unittest -v "${unittest_timing[@]}" "${host_runtime_modules[@]}"
  printf 'CI_PHASE phase=host-runtime seconds=%s exit=0\n' "$((SECONDS - phase_started))"
  exit
fi

shell_files=(
  scripts/search-ci.sh
  scripts/ci/install-compose.sh
  scripts/ci/install-test-engine.sh
  scripts/ci/install-registry-mirror.sh
  scripts/ci/runtime-imports.sh
  scripts/ci/python-unused.sh
  scripts/ci/python-lint.sh
  scripts/ci/install-gitleaks.sh
  scripts/ci/source-package.sh
  scripts/ci/source-restore.sh
  scripts/bootstrap-catalog.sh
  scripts/search-lib.sh
  scripts/test-search-api.sh
  scripts/search-web.sh
  scripts/test-search-web.sh
)
bash -n "${shell_files[@]}"
shellcheck_image='mirror.gcr.io/koalaman/shellcheck:v0.10.0@sha256:2097951f02e735b613f4a34de20c40f937a6c8f18ecb170612c88c34517221fb'
python3 -B scripts/ci/registry.py pull "$shellcheck_image"
docker run --rm --pull never --network none \
  --mount "type=bind,src=$project_dir,dst=/mnt,readonly" \
  "$shellcheck_image" \
  -x "${shell_files[@]}"

if [[ "$phase" == host-core ]]; then
  ci_contract_modules=()
  candidate_contract_modules=()
  host_runtime_modules=()
fi
phase_started=$SECONDS
python3 -m unittest -v "${unittest_timing[@]}" \
  search.tests.test_conversation_rule_registry \
  search.tests.test_catalog_bundle \
  search.tests.test_retrieval_results \
  search.tests.test_scope \
  search.tests.test_http_transport \
  search.tests.test_admission \
  search.tests.test_serialization \
  search.tests.test_secrets \
  search.tests.test_eligibility \
  search.tests.test_local_backend \
  search.tests.test_readiness \
  search.tests.test_temporal_spatial \
  search.tests.test_index_filters \
  search.tests.test_index \
  search.tests.test_catalog_presentation \
  search.tests.test_time_context \
  search.tests.test_reranker_service \
  tests.test_prepare_search_models \
  tests.test_measure_search_capacity \
  tests.test_catalog_bootstrap \
  "${ci_contract_modules[@]}" \
  tests.unit.deployment.test_ci_compose_install \
  tests.unit.deployment.test_ci_registry \
  tests.unit.deployment.test_ci_workflows \
  tests.unit.deployment.test_contribution \
  tests.unit.deployment.test_repository_layout \
  tests.unit.deployment.test_runtime_dependencies \
  tests.unit.deployment.frontend.test_policy \
  tests.unit.deployment.frontend.test_traces \
  tests.unit.deployment.frontend.test_access \
  tests.unit.deployment.frontend.test_wrapper \
  tests.unit.deployment.frontend.test_alert \
  tests.unit.deployment.test_python_package_layout \
  tests.unit.deployment.test_product_module_boundaries \
  tests.unit.deployment.test_runtime_import_gate \
  tests.unit.deployment.test_python_unused_gate \
  tests.unit.operations.test_config \
  tests.unit.operations.test_volume_config \
  tests.unit.operations.test_doctor \
  tests.unit.operations.test_heartbeat \
  tests.unit.operations.test_cli \
  tests.unit.operations.test_lifecycle \
  tests.unit.operations.test_lifecycle_diagnostics \
  tests.unit.operations.test_bounded_json \
  tests.unit.operations.test_phase_timer \
  tests.unit.deployment.test_teardown \
  tests.unit.deployment.test_cutover \
  tests.unit.deployment.test_session_store \
  tests.unit.deployment.test_catalog_stop \
  tests.unit.catalog.test_resource_context \
  tests.unit.catalog.test_format_evidence \
  tests.unit.operations.test_recovery_boundaries \
  tests.unit.operations.test_private_up \
  tests.unit.operations.test_activation_outcome \
  tests.unit.operations.test_status \
  tests.unit.operations.test_runtime_docker_diagnostics \
  tests.unit.operations.test_runtime_policy_diagnostics \
  tests.unit.deployment.test_first_activation \
  tests.unit.operations.test_product_restore_cli \
  tests.unit.operations.test_public_entry_cli \
  tests.unit.operations.test_metadata_sync \
  tests.unit.operations.test_metadata_storage \
  tests.unit.operations.metadata.test_source \
  tests.unit.operations.metadata.test_sync_parity \
  tests.unit.operations.metadata.test_visibility \
  tests.unit.operations.test_withdrawals \
  tests.unit.operations.test_refresh \
  tests.unit.operations.test_routed_catalog \
  tests.unit.operations.documents.test_source \
  tests.unit.operations.documents.test_cache \
  tests.unit.operations.documents.test_derivation \
  tests.unit.operations.documents.test_extractor \
  tests.unit.operations.documents.test_controller \
  tests.unit.operations.documents.test_batches \
  tests.unit.operations.documents.test_sets \
  tests.unit.jobs.test_queue \
  tests.unit.jobs.test_cli \
  tests.unit.jobs.test_pueue \
  tests.unit.jobs.test_namespace \
  tests.unit.jobs.test_sources \
  tests.unit.jobs.test_profiles \
  tests.unit.jobs.test_execution \
  tests.unit.jobs.test_archive \
  tests.unit.jobs.test_archive_sources \
  tests.unit.jobs.test_archive_integration \
  tests.unit.operations.documents.test_enrichment \
  tests.unit.operations.test_private_io \
  tests.unit.operations.test_namespace \
  tests.unit.quality.test_evaluator \
  tests.unit.quality.test_cli \
  tests.unit.quality.test_batches \
  tests.unit.quality.test_batches_cli \
  tests.unit.operations.test_bounded_process \
  tests.unit.operations.test_model_source \
  tests.unit.operations.test_model_cache \
  tests.unit.operations.test_model_volume \
  tests.unit.catalog.test_backend \
  tests.unit.catalog.test_commands \
  tests.unit.catalog.test_runtime \
  tests.unit.catalog.test_volumes \
  tests.unit.catalog.test_execution \
  tests.unit.catalog.test_results \
  tests.unit.catalog.test_module_boundaries \
  tests.unit.catalog.test_safe_inputs \
  tests.unit.operations.test_vector_inputs \
  tests.unit.catalog.test_chunks \
  tests.unit.catalog.test_direct_writer \
  tests.unit.catalog.test_reuse \
  tests.unit.catalog.test_projection \
  tests.unit.catalog.test_access \
  tests.unit.catalog.test_transport \
  tests.unit.catalog.test_query \
  tests.unit.catalog.test_legacy_query \
  tests.unit.catalog.test_client_lease \
  tests.unit.deployment.test_source_artifact \
  tests.unit.deployment.test_ci_gitleaks_install \
  tests.unit.deployment.test_composition \
  tests.unit.deployment.test_network_pool \
  tests.unit.deployment.gpu.test_snapshot \
  tests.unit.deployment.gpu.test_collect \
  tests.unit.deployment.gpu.test_volumes \
  tests.unit.deployment.test_edge_tls \
  tests.unit.deployment.test_edge_tls_ssh \
  tests.unit.deployment.test_source_bundle \
  tests.unit.deployment.test_tls \
  tests.unit.deployment.test_tls_expiry \
  tests.unit.deployment.images.test_build \
  tests.unit.deployment.images.test_staging \
  tests.unit.deployment.images.test_retention \
  tests.unit.deployment.images.test_fixtures \
  tests.unit.deployment.test_credentials \
  tests.unit.deployment.test_inference \
  tests.unit.deployment.test_resident_models \
  "${candidate_contract_modules[@]}" \
  tests.unit.deployment.candidate.test_probe \
  tests.unit.deployment.candidate.test_catalog \
  tests.unit.deployment.candidate.test_controller \
  tests.unit.deployment.candidate.test_cli \
  tests.unit.deployment.provider.test_contract \
  tests.unit.deployment.provider.test_authority \
  tests.unit.deployment.provider.test_adoption \
  tests.unit.deployment.provider.test_runtime \
  tests.unit.operations.test_state_binding \
  tests.unit.deployment.candidate.batch.test_capture \
  tests.unit.deployment.candidate.batch.test_probe \
  tests.unit.deployment.candidate.batch.test_execution \
  tests.unit.deployment.candidate.batch.test_budget \
  tests.unit.deployment.images.test_authority \
  tests.unit.deployment.test_runtime_docker \
  tests.unit.deployment.test_inference_runtime \
  tests.unit.deployment.test_process_identity \
  "${host_runtime_modules[@]}" \
  tests.unit.operations.test_runtime_model_policy \
  tests.unit.operations.test_runtime_probe \
  tests.test_search_dictionary_permissions \
  tests.test_search_gitignore_policy \
  tests.test_search_image_hardening \
  tests.test_search_runtime_helpers \
  tests.test_validate_catalog_compose
printf 'CI_PHASE phase=host-unit seconds=%s exit=0\n' "$((SECONDS - phase_started))"

phase_started=$SECONDS
python3 - <<'PY'
from pathlib import Path

roots = (Path("search"), Path("deploy/docker"))
files = [
    Path("scripts/read_env.py"),
    Path("scripts/search_dictionary_permissions.py"),
    Path("scripts/search_model_source.py"),
    Path("scripts/validate_catalog_compose.py"),
]
for root in roots:
    files.extend(root.rglob("*.py"))
for path in sorted(set(files)):
    compile(path.read_text(encoding="utf-8"), str(path), "exec")
print("Search Python syntax checks passed.")
PY
printf 'CI_PHASE phase=python-syntax seconds=%s exit=0\n' "$((SECONDS - phase_started))"

phase_started=$SECONDS
normalized_cpu_config="$(mktemp)"
trap 'rm -f -- "$normalized_cpu_config"' EXIT HUP INT TERM
docker compose \
  --env-file deploy/env/catalog.env.example \
  --file deploy/compose/compose.catalog.yaml \
  config --format json >"$normalized_cpu_config"
python3 scripts/validate_catalog_compose.py <"$normalized_cpu_config"
printf 'CI_PHASE phase=catalog-config seconds=%s exit=0\n' "$((SECONDS - phase_started))"

echo "Search-only CI checks passed."
if [[ "$phase" == all ]]; then
  run_api_checks
fi
