"""Private product CLI. Credentials and raw Docker output are never printed."""

from __future__ import annotations

import argparse
import importlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PUBLIC_COMMANDS = frozenset(
    {
        "prepare-public-entry",
        "up-public-entry",
        "update-public-entry",
        "rollback-public-entry",
        "public-entry-mode",
        "check-public-entry-storage",
    }
)
PROVIDER_COMMANDS = frozenset(
    {"adopt-backend-provider", "check-backend-provider"}
)

# Only exact operator-owned exception classes and fixed literals may add a
# diagnostic. Error owners are loaded only when their failure is encountered.

_PRIVATE_RUNTIME_COMMANDS = frozenset(
    {
        "up-private",
        "refresh-catalog",
        "start-inference",
        "start-release",
        "prepare-gateway",
        "activate-gateway",
    }
)

_RUNTIME_DOCKER_CODES = frozenset(
    {
        "inference_command_budget_invalid",
        "inference_client_guard_invalid",
        "inference_command_budget",
        "inference_command_invalid",
        "inference_output_limit",
        "inference_command_timeout",
        "inference_command_failed",
        "inference_gpu_ownership_blocked",
        "inference_recorded_slot_holds_gpu",
        "inference_image_inspection_invalid",
        "inference_container_inventory_invalid",
        "inference_network_inventory_invalid",
        "inference_partial_state_recovery_required",
        "inference_completed_runtime_changed",
        "inference_start_identity_changed",
    }
)

# The slot a GPU refusal names; equal to the inference owner's pattern, which
# the failure path does not import.
_INFERENCE_SLOT = re.compile(r"inference-[0-9a-f]{12}\Z")

_GATEWAY_COMMANDS = frozenset(
    {"up-private", "refresh-catalog", "prepare-gateway", "activate-gateway"}
)

_INFERENCE_RUNTIME_CODES = frozenset(
    {
        "inference_runtime_resource_or_health_changed",
        "inference_runtime_network_peers_changed",
        "inference_runtime_snapshot_invalid",
    }
)

# Release codes raised only to summarize the component error they replace
# (``except ...: raise ReleaseError(code) from None``).
SUMMARY_CODES = frozenset(
    {"release_verification_failed", "release_acceptance_probe_failed"}
)

# Every code the release controller, its runtime observer and its
# acceptance probe raise; a CLI test compares these with the source.
_RELEASE_CODES = frozenset(
    {
        "release_acceptance_blocked",
        "release_acceptance_invalid",
        "release_acceptance_probe_failed",
        "release_api_identity_changed",
        "release_authority_changed",
        "release_catalog_runtime_changed",
        "release_client_configuration_changed",
        "release_completed_required",
        "release_completed_runtime_changed",
        "release_compose_interpolation_forbidden",
        "release_daemon_unsupported",
        "release_existing_runtime_not_adopted",
        "release_inference_incomplete",
        "release_inference_inventory_changed",
        "release_inference_receipt_changed",
        "release_network_snapshot_invalid",
        "release_operation_deadline",
        "release_partial_state_recovery_required",
        "release_peer_catalog_changed",
        "release_peer_gateway_changed",
        "release_peer_pointer_changed",
        "release_product_state_invalid",
        "release_retention_limit",
        "release_runtime_changed_during_acceptance",
        "release_runtime_changed_during_verification",
        "release_runtime_identity_collision",
        "release_runtime_inventory_changed",
        "release_runtime_snapshot_invalid",
        "release_session_project_collision",
        "release_session_store_unverified",
        "release_source_image_changed",
        "release_state_inventory_changed",
        "release_unknown_state",
        "release_verification_failed",
    }
)

# Refusals to start beside the routed release; the controller reraises
# them as release errors with the same code.
_RELEASE_PEER_CODES = frozenset(
    {
        "release_peer_api_identity_changed",
        "release_peer_catalog_changed",
        "release_peer_catalog_not_shared",
        "release_peer_catalog_unverified",
        "release_peer_image_changed",
        "release_peer_images_unverified",
        "release_peer_inference_not_shared",
        "release_peer_pointer_unsupported",
        "release_peer_profile_incompatible",
        "release_peer_records_invalid",
        "release_peer_standby_recorded",
        "release_peer_runtime_changed",
        "release_peer_switch_open",
    }
)

_RELEASE_RUNTIME_CODES = frozenset(
    {
        "release_runtime_api_image_env_changed",
        "release_runtime_client_lease_invalid",
        "release_runtime_command_changed",
        "release_runtime_container_invalid",
        "release_runtime_embedding_plan_invalid",
        "release_runtime_environment_changed",
        "release_runtime_environment_invalid",
        "release_runtime_health_plan_invalid",
        "release_runtime_healthcheck_changed",
        "release_runtime_identity_changed",
        "release_runtime_identity_collision",
        "release_runtime_image_contract_changed",
        "release_runtime_image_identity_changed",
        "release_runtime_image_revision_changed",
        "release_runtime_inventory_invalid",
        "release_runtime_mount_plan_invalid",
        "release_runtime_mounts_changed",
        "release_runtime_network_attachment_changed",
        "release_runtime_network_inventory_changed",
        "release_runtime_process_changed",
        "release_runtime_public_contract_changed",
        "release_runtime_publishes_port",
        "release_runtime_resource_plan_invalid",
        "release_runtime_resource_policy_changed",
        "release_runtime_service_plan_invalid",
        "release_runtime_shared_client_changed",
        "release_runtime_snapshot_invalid",
        "release_runtime_user_plan_invalid",
        "release_runtime_web_alias_changed",
        "release_runtime_web_plan_invalid",
        "release_runtime_website_peers_changed",
    }
)

_RELEASE_PROBE_CODES = frozenset(
    {
        "release_probe_api_contract_invalid",
        "release_probe_clock_invalid",
        "release_probe_command_failed",
        "release_probe_deadline_exceeded",
        "release_probe_identity_invalid",
        "release_probe_output_invalid",
        "release_probe_warmup_contract_invalid",
        "release_probe_web_contract_invalid",
    }
)

# Every catalog module raises the shared policy RuntimeError; a test keeps
# this list equal to the codes their source can raise.
_CATALOG_RUNTIME_CODES = frozenset(
    {
        "catalog_admin_bundle_id_invalid",
        "catalog_build_source_is_dirty",
        "catalog_container_inventory_invalid",
        "catalog_healthcheck_duration_invalid",
        "catalog_image_build_context_already_used",
        "catalog_image_id_file_changed",
        "catalog_image_id_file_name_invalid",
        "catalog_image_id_file_unsafe",
        "catalog_image_id_not_immutable",
        "catalog_image_identity_changed",
        "catalog_image_identity_invalid",
        "catalog_image_override_changed_other_policy",
        "catalog_image_receipt_invalid",
        "catalog_image_source_labels_changed",
        "catalog_image_source_receipt_changed",
        "catalog_image_stage_receipt_changed",
        "catalog_image_stage_requires_explicit_recovery",
        "catalog_image_stage_requires_fresh_prepared_slot",
        "catalog_ollama_registry_digest_changed",
        "catalog_operation_lock_changed",
        "catalog_operation_lock_unsafe",
        "catalog_plan_differs_from_sealed_record",
        "catalog_plan_invalid",
        "catalog_prebuilt_images_differ_from_runtime",
        "catalog_prebuilt_images_differ_from_stage",
        "catalog_query_authority_changed",
        "catalog_query_authority_deadline_exceeded",
        "catalog_query_complete_evidence_missing",
        "catalog_query_history_invalid_or_full",
        "catalog_query_identity_changed",
        "catalog_query_inventory_changed",
        "catalog_query_orphan_evidence",
        "catalog_query_peer_changed",
        "catalog_query_permissions_or_projection_changed",
        "catalog_query_read_probe_failed",
        "catalog_query_receipt_changed",
        "catalog_query_recovery_required",
        "catalog_query_report_invalid",
        "catalog_query_runtime_changed",
        "catalog_query_runtime_observer_invalid",
        "catalog_query_runtime_snapshot_invalid",
        "catalog_query_secret_changed",
        "catalog_query_secret_invalid",
        "catalog_query_source_changed",
        "catalog_query_vector_evidence_changed",
        "catalog_registry_reference_not_reviewed",
        "catalog_runner_invalid",
        "catalog_runtime_command_changed",
        "catalog_runtime_duplicate_environment",
        "catalog_runtime_duplicate_ulimit",
        "catalog_runtime_environment_changed",
        "catalog_runtime_healthcheck_changed",
        "catalog_runtime_identity_changed",
        "catalog_runtime_memory_bytes_invalid",
        "catalog_runtime_mounts_changed",
        "catalog_runtime_network_attachments_changed",
        "catalog_runtime_network_inventory_changed",
        "catalog_runtime_network_namespace_changed",
        "catalog_runtime_network_peers_changed",
        "catalog_runtime_not_healthy",
        "catalog_runtime_publishes_a_port",
        "catalog_runtime_receipt_changed",
        "catalog_runtime_resource_policy_changed",
        "catalog_runtime_service_inventory_changed",
        "catalog_runtime_snapshot_option_invalid",
        "catalog_runtime_ulimits_invalid",
        "catalog_runtime_volume_binding_changed",
        "catalog_runtime_volume_driver_changed",
        "catalog_runtime_volume_options_changed",
        "catalog_runtime_volume_profile_changed",
        "catalog_security_material_changed",
        "catalog_source_revision_changed",
        "catalog_start_is_quarantined",
        "catalog_start_requires_explicit_recovery",
        "catalog_tmpfs_duplicate",
        "catalog_tmpfs_invalid",
        "catalog_shadow_baseline_mismatch",
        "catalog_shadow_bootstrap_options_invalid",
        "catalog_shadow_cache_miss_limit",
        "catalog_shadow_embedding_cpu_invalid",
        "catalog_shadow_source_mismatch",
        "catalog_shadow_known_id_unverified",
        "catalog_shadow_routed_catalog_exists",
        "catalog_shadow_routing_unverified",
        "catalog_shadow_write_block_unverified",
        "catalog_vector_budget_invalid",
        "catalog_vector_completion_evidence_missing",
        "catalog_vector_expected_inputs_invalid",
        "catalog_vector_inputs_changed",
        "catalog_vector_reuse_evidence_invalid",
        "catalog_vector_reuse_export_invalid",
        "catalog_vector_runtime_changed",
        "catalog_vector_runtime_receipt_changed",
        "catalog_volume_existing_without_receipt",
        "catalog_volume_helper_declares_extra_volumes",
        "catalog_volume_helper_identity_changed",
        "catalog_volume_helper_image_invalid",
        "catalog_volume_inventory_invalid",
        "catalog_volume_metadata_changed",
        "catalog_volume_operator_must_be_nonroot",
        "catalog_volume_ownership_changed",
        "catalog_volume_profile_changed",
        "catalog_volume_receipt_changed",
        "catalog_volume_requires_explicit_recovery",
        "catalog_volume_start_intent_changed",
        "catalog_image_service_invalid",
        "catalog_legacy_slot_read_only",
    }
)
_CATALOG_ACCESS_CODES = frozenset(
    {
        "catalog_access_binding_changed",
        "catalog_access_binding_invalid",
        "catalog_access_bundle_invalid",
        "catalog_access_identity_invalid",
        "catalog_access_identity_recovery_required",
        "catalog_access_permissions_changed",
        "catalog_access_privilege_probe_failed",
        "catalog_access_provision_failed",
        "catalog_access_recovery_required",
        "catalog_access_search_incomplete",
        "catalog_access_secret_changed",
        "catalog_access_secret_invalid",
        "catalog_access_transport_failed",
    }
)

_CATALOG_PROJECTION_CODES = frozenset(
    {
        "catalog_projection_bundle_invalid",
        "catalog_projection_capture_invalid",
        "catalog_projection_chunk_content_invalid",
        "catalog_projection_document_changed",
        "catalog_projection_county_changed",
        "catalog_projection_resource_context_changed",
        "catalog_projection_document_invalid",
        "catalog_projection_index_changed",
        "catalog_projection_index_invalid",
        "catalog_projection_inventory_changed",
        "catalog_projection_inventory_incomplete",
        "catalog_projection_mapping_changed",
        "catalog_projection_partial_search",
        "catalog_projection_partial_shards",
        "catalog_projection_request_failed",
        "catalog_projection_requires_one_index",
        "catalog_projection_response_invalid",
        "catalog_projection_transport_failed",
        "catalog_projection_vector_invalid",
        "catalog_projection_vector_mapping_invalid",
        "catalog_projection_vectors_incomplete",
    }
)


def _catalog_error_policy(owner):
    if owner == "search.operations.catalog.policy":
        from search.operations.catalog.policy import DIRECT_WRITE_CODES
        from search.operations.catalog.policy import (
            RuntimeError as CatalogRuntimeError,
        )

        return CatalogRuntimeError, _CATALOG_RUNTIME_CODES | DIRECT_WRITE_CODES
    elif owner == "search.operations.catalog.access":
        from search.operations.catalog.access import AccessError

        return AccessError, _CATALOG_ACCESS_CODES
    else:
        from search.operations.catalog.projection import ProjectionError

        return ProjectionError, _CATALOG_PROJECTION_CODES


_PRIVATE_RUNTIME_POLICIES = {
    "search.operations.deployment.runtime_docker": (
        "InferenceError",
        _RUNTIME_DOCKER_CODES,
    ),
    "search.operations.deployment.inference_runtime": (
        "InferenceRuntimeError",
        _INFERENCE_RUNTIME_CODES,
    ),
    "search.operations.deployment.release.controller": (
        "ReleaseError",
        _RELEASE_CODES | _RELEASE_PEER_CODES,
    ),
    "search.operations.deployment.release.runtime": (
        "ReleaseRuntimeError",
        _RELEASE_RUNTIME_CODES,
    ),
    "search.operations.deployment.release.probe": (
        "ReleaseProbeError",
        _RELEASE_PROBE_CODES,
    ),
}


def _private_runtime_error_policy(owner):
    name, codes = _PRIVATE_RUNTIME_POLICIES[owner]
    return getattr(importlib.import_module(owner), name), codes


def _product_error_policy(owner):
    if owner == "search.operations.lifecycle":
        from search.operations import lifecycle

        return lifecycle.UpPrivateError, lifecycle.UP_PRIVATE_ERROR_CODES
    elif owner == "search.operations.deployment.provider.contract":
        from search.operations.deployment.provider import contract

        return contract.ProviderError, contract.ERROR_CODES
    else:
        from search.operations.deployment.payload import (
            restore as product_restore,
        )

        return product_restore.ProductRestoreError, product_restore.ERROR_CODES


def _lifecycle_error_policy(_owner):
    from search.operations import lifecycle_errors

    return lifecycle_errors.ProductLifecycleError, lifecycle_errors.ERROR_CODES


def _model_error_policy(owner):
    if owner == "search.operations.model_cache":
        from search.operations import model_cache

        return model_cache.ModelCacheError, model_cache.ERROR_CODES
    from search.operations import model_integrity

    return model_integrity.ModelIntegrityError, model_integrity.ERROR_CODES


def _state_error_policy(owner):
    if owner == "search.operations.config":
        from search.operations.config import ProductStorageError

        return ProductStorageError, frozenset(
            {"product_model_cache_storage_not_local"}
        )
    from search.operations import state

    return state.ProductStateError, state.ERROR_CODES


def _heartbeat_error_policy(owner):
    if owner == "search.operations.heartbeat.settings":
        from search.operations.heartbeat import settings

        return settings.HeartbeatSettingsError, settings.ERROR_CODES
    from search.operations.heartbeat import operator

    return operator.HeartbeatOperationError, operator.ERROR_CODES


# Commands that take one option: lifecycle function, its keyword and the
# option that supplies it.
_NAMED_TARGETS = {
    "switch-gateway": ("switch_gateway", "recover", "recover"),
    "stop-inference": ("stop_inference", "slot", "inference"),
    "stop-catalog": ("stop_catalog", "slot", "catalog"),
    "withdraw-dataset": ("withdraw_dataset", "dataset_id", "dataset_id"),
    "restore-dataset": ("restore_dataset", "dataset_id", "dataset_id"),
}


def _withdrawal_error_policy(_owner):
    from search.operations import withdrawals

    return withdrawals.WithdrawalError, withdrawals.ERROR_CODES


def _teardown_error_policy(owner):
    if owner == "search.operations.deployment.catalog_retire":
        from search.operations.deployment import catalog_retire

        return catalog_retire.CatalogRetireError, catalog_retire.ERROR_CODES
    if owner == "search.operations.deployment.catalog_stop":
        from search.operations.deployment import catalog_stop

        return catalog_stop.CatalogStopError, catalog_stop.ERROR_CODES
    from search.operations.deployment import teardown

    return teardown.TeardownError, teardown.ERROR_CODES


def _image_error_policy(owner):
    if owner == "search.operations.deployment.images.staging":
        from search.operations.deployment.images import staging

        return staging.ImageStagingError, staging.ERROR_CODES
    else:
        from search.operations.deployment.images import retention

        return retention.RetentionError, retention.ERROR_CODES


def _gateway_error_policy(owner):
    if owner == "search.operations.deployment.gateway.preparation":
        from search.operations.deployment.gateway import preparation

        return preparation.GatewayError, preparation.ERROR_CODES
    elif owner == "search.operations.deployment.gateway.switch":
        from search.operations.deployment.gateway import switch

        return switch.SwitchError, switch.ERROR_CODES
    elif owner == "search.operations.deployment.gateway.recovery":
        from search.operations.deployment.gateway import recovery

        return recovery.RecoveryError, recovery.ERROR_CODES
    elif owner == "search.operations.deployment.restart.controller":
        from search.operations.deployment.restart import controller

        return controller.RestartError, controller.ERROR_CODES
    else:
        from search.operations.deployment.gateway import activation

        return activation.GatewayActivationError, activation.ERROR_CODES


def _public_entry_error_policy(owner):
    if owner == "search.operations.deployment.public_entry.profile":
        from search.operations.deployment.public_entry import profile

        return profile.PublicEntryError, profile.OPERATOR_CODES
    if owner == "search.operations.deployment.public_entry.preflight":
        from search.operations.deployment.public_entry import preflight

        return preflight.PublicEntryPreflightError, preflight.ERROR_CODES
    if owner == "search.operations.deployment.public_entry.modes":
        from search.operations.deployment.public_entry import modes

        return modes.ModeError, modes.ERROR_CODES
    else:
        from search.operations.deployment.public_entry import updates

        return updates.PublicEntryUpdateError, updates.ERROR_CODES


def _document_error_policy(owner):
    if owner == "search.operations.documents.extractor":
        from search.operations.documents import extractor

        return extractor.ExtractorError, extractor.ERROR_CODES
    elif owner == "search.operations.documents.controller":
        from search.operations.documents import controller

        return controller.ProfileError, controller.ERROR_CODES
    elif owner == "search.operations.documents.batches":
        from search.operations.documents import batches

        return batches.BatchError, batches.ERROR_CODES
    elif owner == "search.operations.documents.derivation":
        from search.operations.documents import derivation

        return derivation.DerivationError, derivation.ERROR_CODES
    elif owner == "search.operations.documents.sets":
        from search.operations.documents import sets

        return sets.ProfileSetError, sets.ERROR_CODES
    else:
        from search.operations.documents import enrichment

        return enrichment.EnrichmentError, enrichment.ERROR_CODES


def _network_pool_error_policy(_owner):
    from search.operations.shared import network_pool

    return network_pool.NetworkPoolError, network_pool.ERROR_CODES


def _notice_error_policy(_owner):
    from search.web import site_notice

    return site_notice.NoticeError, site_notice.ERROR_CODES


def _cutover_error_policy(_owner):
    from search.operations.deployment import cutover

    return cutover.CutoverError, cutover.ERROR_CODES


# The literal registry is authority for both owners and commands. Resolvers use
# static imports; an exception's metadata can never select another module.
_ERROR_POLICIES = {
    "search.web.site_notice": (frozenset({"notice"}), _notice_error_policy),
    "search.operations.catalog.policy": (None, _catalog_error_policy),
    "search.operations.catalog.access": (None, _catalog_error_policy),
    "search.operations.catalog.projection": (None, _catalog_error_policy),
    "search.operations.deployment.runtime_docker": (
        _PRIVATE_RUNTIME_COMMANDS,
        _private_runtime_error_policy,
    ),
    "search.operations.deployment.inference_runtime": (
        _PRIVATE_RUNTIME_COMMANDS,
        _private_runtime_error_policy,
    ),
    "search.operations.deployment.release.controller": (
        _PRIVATE_RUNTIME_COMMANDS,
        _private_runtime_error_policy,
    ),
    "search.operations.deployment.release.runtime": (
        _PRIVATE_RUNTIME_COMMANDS,
        _private_runtime_error_policy,
    ),
    "search.operations.deployment.release.probe": (
        _PRIVATE_RUNTIME_COMMANDS,
        _private_runtime_error_policy,
    ),
    "search.operations.lifecycle": (
        frozenset({"up-private"}),
        _product_error_policy,
    ),
    "search.operations.lifecycle_errors": (None, _lifecycle_error_policy),
    "search.operations.config": (None, _state_error_policy),
    "search.operations.heartbeat.settings": (None, _heartbeat_error_policy),
    "search.operations.heartbeat.operator": (None, _heartbeat_error_policy),
    "search.operations.state": (None, _state_error_policy),
    "search.operations.model_integrity": (None, _model_error_policy),
    "search.operations.model_cache": (
        frozenset({"sync-model-cache"}),
        _model_error_policy,
    ),
    "search.operations.shared.network_pool": (
        frozenset(
            {
                "start-index",
                "stage-catalog",
                "start-inference",
                "start-release",
                "activate-gateway",
                "up-private",
                "refresh-catalog",
            }
        ),
        _network_pool_error_policy,
    ),
    "search.operations.deployment.teardown": (None, _teardown_error_policy),
    "search.operations.deployment.cutover": (
        frozenset(
            {
                "preflight-update",
                "stop-gateway",
                "refresh-catalog",
                "restore-update-catalog",
            }
        ),
        _cutover_error_policy,
    ),
    "search.operations.deployment.catalog_stop": (
        frozenset(
            {
                "stop-catalog",
                "set-catalog-embedding",
                "retire-catalogs",
                "refresh-catalog",
            }
        ),
        _teardown_error_policy,
    ),
    "search.operations.deployment.catalog_retire": (
        frozenset({"retire-catalogs", "refresh-catalog"}),
        _teardown_error_policy,
    ),
    # Staged-evidence readers in other commands raise the same fixed codes.
    "search.operations.deployment.images.staging": (
        None,
        _image_error_policy,
    ),
    "search.operations.deployment.images.retention": (
        frozenset({"retire-images"}),
        _image_error_policy,
    ),
    "search.operations.withdrawals": (
        frozenset({"check-visibility", "withdraw-dataset", "restore-dataset"}),
        _withdrawal_error_policy,
    ),
    "search.operations.deployment.gateway.preparation": (
        _GATEWAY_COMMANDS,
        _gateway_error_policy,
    ),
    "search.operations.deployment.gateway.activation": (
        _GATEWAY_COMMANDS,
        _gateway_error_policy,
    ),
    "search.operations.deployment.gateway.switch": (
        frozenset({"switch-gateway"}),
        _gateway_error_policy,
    ),
    "search.operations.deployment.gateway.recovery": (
        frozenset({"switch-gateway"}),
        _gateway_error_policy,
    ),
    "search.operations.deployment.restart.controller": (
        frozenset({"recover-runtime"}),
        _gateway_error_policy,
    ),
    "search.operations.deployment.payload.restore": (
        frozenset({"restore-product"}),
        _product_error_policy,
    ),
    "search.operations.deployment.provider.contract": (
        PROVIDER_COMMANDS,
        _product_error_policy,
    ),
    "search.operations.deployment.public_entry.profile": (
        None,
        _public_entry_error_policy,
    ),
    "search.operations.deployment.public_entry.preflight": (
        PUBLIC_COMMANDS,
        _public_entry_error_policy,
    ),
    "search.operations.deployment.public_entry.updates": (
        PUBLIC_COMMANDS | {"prepare-gateway"},
        _public_entry_error_policy,
    ),
    "search.operations.deployment.public_entry.modes": (
        PUBLIC_COMMANDS,
        _public_entry_error_policy,
    ),
    "search.operations.documents.extractor": (
        frozenset({"profile-resources"}),
        _document_error_policy,
    ),
    "search.operations.documents.controller": (
        frozenset({"profile-resources"}),
        _document_error_policy,
    ),
    "search.operations.documents.batches": (
        frozenset({"profile-resources"}),
        _document_error_policy,
    ),
    "search.operations.documents.derivation": (
        frozenset({"profile-resources"}),
        _document_error_policy,
    ),
    "search.operations.documents.sets": (
        frozenset(
            {
                "profile-resources",
                "sync",
                "stage-catalog",
                "up-private",
                "refresh-catalog",
            }
        ),
        _document_error_policy,
    ),
    "search.operations.documents.enrichment": (
        frozenset({"sync", "stage-catalog", "up-private", "refresh-catalog"}),
        _document_error_policy,
    ),
}


def _diagnostic_argument(error):
    arguments = error.args
    if type(arguments) is not tuple or len(arguments) != 1:
        return None
    candidate = arguments[0]
    return candidate if type(candidate) is str else None


def _valid_slot_diagnostic(error, candidate):
    if candidate != "inference_recorded_slot_holds_gpu":
        return True
    slot = error.__dict__.get("inference_slot_to_stop")
    return type(slot) is str and _INFERENCE_SLOT.fullmatch(slot) is not None


def _operator_error_code(error, command):
    error_type = type(error)
    owner = error_type.__module__
    if type(owner) is not str or owner not in _ERROR_POLICIES:
        return None
    commands, resolver = _ERROR_POLICIES[owner]
    if commands is not None and command not in commands:
        return None
    canonical_type, codes = resolver(owner)
    if error_type is not canonical_type:
        return None
    candidate = _diagnostic_argument(error)
    if candidate is None or not _valid_slot_diagnostic(error, candidate):
        return None
    return candidate if candidate in codes else None


def _activation_outcome(error, command):
    owner = type(error).__module__
    if (
        command
        not in {
            "activate-gateway",
            "switch-gateway",
            "up-private",
            "refresh-catalog",
            "stop-gateway",
        }
        or type(owner) is not str
        or owner != "search.operations.state"
    ):
        return None
    from search.operations.state import ActivationOutcomeError

    arguments = error.args
    if (
        type(error) is not ActivationOutcomeError
        or type(arguments) is not tuple
        or len(arguments) != 1
        or type(arguments[0]) is not str
        or arguments[0] != "product_activation_outcome_unconfirmed"
        or "active_changed" not in error.__dict__
    ):
        return None
    changed = error.__dict__["active_changed"]
    if changed is not True and changed is not None:
        return None
    performed = False if command == "stop-gateway" else changed
    return {
        "status": "recovery_required",
        "error_code": "product_activation_outcome_unconfirmed",
        "active_changed": changed,
        "activation_performed": performed,
        "runtime_verified": False,
        "confers_runtime_authority": False,
    }


def _profile_selection(arguments, *, allow_active=False):
    selection = arguments.add_mutually_exclusive_group()
    selection.add_argument(
        "--profile-file",
        type=Path,
        action="append",
        default=[],
        help="explicit private SHA256.json resource profile; repeat up to 20",
    )
    selection.add_argument(
        "--profile-set",
        type=Path,
        help="frozen private resource batch profile set",
    )
    if allow_active:
        selection.add_argument(
            "--carry-active-profiles",
            action="store_true",
            help="carry all routed profiles from the same source snapshot",
        )
    arguments.add_argument(
        "--profile-baseline-bundle",
        type=Path,
        help="captured metadata baseline pinned by the explicit profile set",
    )


def _provider_parsers(commands):
    for name, help_text in (
        (
            "adopt-backend-provider",
            "adopt an already verified native provider",
        ),
        (
            "check-backend-provider",
            "verify the registered provider and clients",
        ),
    ):
        entry = commands.add_parser(name, help=help_text)
        entry.add_argument("--control-config", type=Path, required=True)
        if name == "adopt-backend-provider":
            entry.add_argument("--bootstrap", type=Path, required=True)
            entry.add_argument("--expected-bootstrap-sha256", required=True)


def _tls_inventory_options(command):
    command.add_argument(
        "--vm-tls-dir", type=Path, help="local copy of public VM certificates"
    )
    command.add_argument(
        "--vm-local-tls-dir",
        type=Path,
        help="actual VM TLS generation on this host, including key metadata",
    )


def _package_admission_options(command):
    command.add_argument(
        "--package",
        type=Path,
        help="check an already restored private package",
    )
    command.add_argument("--expected-revision")
    command.add_argument("--expected-manifest-sha256")
    command.add_argument(
        "--docker-socket",
        type=Path,
        help="absolute local Unix socket for the product's Docker daemon",
    )


def _restore_limits(command):
    command.add_argument("--min-driver-version")
    command.add_argument("--min-state-free-bytes", type=int)
    command.add_argument("--min-docker-free-bytes", type=int)
    command.add_argument(
        "--restored-source",
        type=Path,
        help="check the restored checkout's revision instead of this checkout",
    )


def _model_commands(commands):
    sync = commands.add_parser(
        "sync-model-cache", help="publish a verified local model volume"
    )
    sync.add_argument("--destination", type=Path, help="legacy host cache")
    migrate = commands.add_parser(
        "migrate-model-state",
        help="migrate or restore the product model identity",
    )
    actions = migrate.add_mutually_exclusive_group(required=True)
    actions.add_argument("--target-config", type=Path)
    actions.add_argument("--rollback", action="store_true")


def _heartbeat_parser(commands):
    parser = commands.add_parser(
        "heartbeat", help="manage external heartbeats"
    )
    actions = parser.add_subparsers(dest="heartbeat_action", required=True)
    for action in ("run-host", "install-host", "disable-host", "remove-host"):
        actions.add_parser(action)
    for action in (
        "install-office-vm",
        "disable-office-vm",
        "remove-office-vm",
    ):
        office = actions.add_parser(action)
        office.add_argument("--ssh-target", required=True)
        if action == "install-office-vm":
            office.add_argument("--office-ca", type=Path)


def _index_tls_parser(commands):
    # Defined here so CLI startup does not import the deployment package.
    parser = commands.add_parser(
        "index-tls",
        help="issue and inspect the internal k3s index certificates",
    )
    actions = parser.add_subparsers(dest="tls_action", required=True)
    actions.add_parser("create-ca").add_argument("directory", type=Path)
    issue = actions.add_parser("issue-node")
    issue.add_argument("ca", type=Path)
    issue.add_argument("directory", type=Path)
    issue.add_argument("--dns-name", required=True)
    issue.add_argument("--loopback-ip", required=True)
    bundle = actions.add_parser("bundle")
    for name in ("old", "new", "output"):
        bundle.add_argument(name, type=Path)
    expiry = actions.add_parser("expiry")
    expiry.add_argument("input", type=Path)
    expiry.add_argument("--secret-json", action="store_true")


def _notice_parser(commands):
    notice = commands.add_parser(
        "notice", help="manage a website announcement"
    )
    notice.add_argument("--kubeconfig", help="kubeconfig for the k3s site")
    notice.add_argument("--namespace", help="namespace of the k3s web site")
    actions = notice.add_subparsers(dest="notice_action", required=True)
    publish = actions.add_parser("set")
    for field in ("start", "end", "kind", "text"):
        publish.add_argument("--" + field, required=True)
    actions.add_parser("show")
    actions.add_parser("clear")


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument(
        "--config",
        type=Path,
        help="operator-owned 0600 product JSON; required for runtime commands",
    )
    commands = result.add_subparsers(dest="command", required=True)
    _heartbeat_parser(commands)
    _notice_parser(commands)
    _index_tls_parser(commands)
    _provider_parsers(commands)
    _model_commands(commands)
    restore = commands.add_parser(
        "restore-product",
        help=(
            "verify a trusted product package and restore source "
            "without runtime configuration"
        ),
    )
    restore.add_argument("--package", type=Path, required=True)
    restore.add_argument("--expected-revision", required=True)
    restore.add_argument("--expected-manifest-sha256", required=True)
    restore.add_argument("--destination", type=Path, required=True)
    profiles = commands.add_parser(
        "profile-resources",
        help="prepare, process, derive or inspect offline CSV/PDF profiles",
    )
    actions = profiles.add_subparsers(dest="profile_action", required=True)
    prepare = actions.add_parser(
        "prepare", help="freeze an explicit resource selection"
    )
    prepare.add_argument("--bundle", type=Path, required=True)
    prepare.add_argument("--expected-manifest-sha256", required=True)
    prepare.add_argument("--state-root", type=Path, required=True)
    prepare.add_argument("--resource-id-file", type=Path, required=True)
    prepare.add_argument(
        "--encoding", choices=("utf-8", "cp950", "utf-16"), default="utf-8"
    )
    prepare.add_argument(
        "--header-policy",
        choices=("first-record", "absent"),
        default="first-record",
        help=(
            "explicit CSV first-row assumption; not automatic header "
            "confirmation"
        ),
    )
    run = actions.add_parser(
        "run", help="process at most 20 pending resource files"
    )
    run.add_argument("--bundle", type=Path, required=True)
    run.add_argument("--state-root", type=Path, required=True)
    run.add_argument("--expected-plan-sha256", required=True)
    run.add_argument("--max-resources", type=int, default=20)
    run.add_argument("--retry-failed", action="store_true")
    derive = actions.add_parser(
        "derive", help="reuse verified frozen input for a new metadata plan"
    )
    derive.add_argument("--source-bundle", type=Path, required=True)
    derive.add_argument("--source-state-root", type=Path, required=True)
    derive.add_argument("--expected-source-plan-sha256", required=True)
    derive.add_argument("--bundle", type=Path, required=True)
    derive.add_argument("--state-root", type=Path, required=True)
    derive.add_argument("--expected-plan-sha256", required=True)
    derive.add_argument("--max-resources", type=int, default=20)
    derive.add_argument("--max-bytes", type=int, default=320 * 1024**2)
    derive.add_argument("--wall-seconds", type=int, default=300)
    status = actions.add_parser(
        "status", help="inspect saved resource progress"
    )
    status.add_argument("--state-root", type=Path, required=True)
    status.add_argument("--expected-plan-sha256", required=True)
    for command in (
        "prepare-public-entry",
        "up-public-entry",
        "update-public-entry",
    ):
        entry = commands.add_parser(
            command,
            help=(
                "prepare/start a separate loopback authenticated CPU "
                "website; no GPU changes"
            ),
        )
        entry.add_argument("--entry-config", type=Path, required=True)
        backend = entry.add_mutually_exclusive_group(required=True)
        backend.add_argument("--release-compose", type=Path)
        backend.add_argument("--native-gateway", action="store_true")
        entry.add_argument("--web-image")
        entry.add_argument("--web-nginx-image")
        if command == "up-public-entry":
            entry.add_argument(
                "--reuse-stopped-state",
                action="store_true",
                help="reuse Redis and Anubis data from a retired public entry",
            )
    rollback = commands.add_parser(
        "rollback-public-entry",
        help="restore the recorded website image pair; retain Redis quotas",
    )
    rollback.add_argument("--entry-config", type=Path, required=True)
    mode = commands.add_parser(
        "public-entry-mode",
        help="inspect, switch or restore the sealed public admission mode",
    )
    mode.add_argument("--entry-config", type=Path, required=True)
    # Parser construction also serves commands that never load deployment.
    mode.add_argument(
        "selection",
        choices=("normal", "tightened", "maintenance", "status", "previous"),
    )
    storage = commands.add_parser(
        "check-public-entry-storage",
        help="check retained public entry data before an upgrade",
    )
    storage.add_argument("--entry-config", type=Path, required=True)
    doctor = commands.add_parser(
        "doctor", help="read-only storage, GPU, model and certificate checks"
    )
    doctor.add_argument(
        "--deep", action="store_true", help="SHA256-check all model blobs"
    )
    doctor.add_argument(
        "--heartbeat-only",
        action="store_true",
        help="read heartbeat status only",
    )
    doctor.add_argument(
        "--heartbeat-office-ssh",
        help="read the office receipt over an existing SSH management target",
    )
    _tls_inventory_options(doctor)
    _package_admission_options(doctor)
    _restore_limits(doctor)
    sync = commands.add_parser(
        "sync", help="cache public metadata; never alter the live index"
    )
    sync.add_argument(
        "--snapshot", type=Path, help="absolute JSONL(.gz), no network"
    )
    sync.add_argument(
        "--force", action="store_true", help="bypass opt-in cache TTL"
    )
    _profile_selection(sync)
    sync.add_argument("--baseline-bundle", type=Path)
    sync.add_argument("--baseline-manifest-sha256")
    status = commands.add_parser(
        "status", help="local staging receipts and TLS inventory"
    )
    _tls_inventory_options(status)
    commands.add_parser(
        "prepare-secrets",
        help=(
            "create/reverify product-owned API key; never emit or "
            "rotate its bytes"
        ),
    )
    for name, help_text in (
        ("start-inference", "start/reverify private GPU inference services"),
        ("prepare-gateway", "verify the release and stage a gateway route"),
        ("activate-gateway", "activate a prepared gateway route"),
    ):
        _target_source_option(commands.add_parser(name, help=help_text))
    start_release = commands.add_parser(
        "start-release", help="start/reverify the private website release"
    )
    _target_source_option(start_release)
    start_release.add_argument(
        "--keep-failed-release",
        action="store_true",
        help="keep a new release for debugging if acceptance fails",
    )
    switch = commands.add_parser(
        "switch-gateway",
        help=(
            "route this checkout's standby binding; the routed release "
            "keeps running as previous and the outage lasts seconds"
        ),
    )
    recover = switch.add_mutually_exclusive_group()
    recover.add_argument(
        "--recover",
        choices=("resume", "abort"),
        help="recover an interrupted switch from the target checkout",
    )
    recover.add_argument(
        "--resume",
        dest="recover",
        action="store_const",
        const="resume",
        help=(
            "finish an interrupted switch; run from the checkout of the "
            "release it was routing to"
        ),
    )
    recover.add_argument(
        "--abort",
        dest="recover",
        action="store_const",
        const="abort",
        help=(
            "undo an interrupted switch; run from the checkout of the "
            "release it was routing from"
        ),
    )
    commands.add_parser(
        "recover-runtime",
        help=(
            "after a container or host restart: start only stopped "
            "recorded containers, reverify the routed runtime and record "
            "a runtime epoch from the routed release checkout, or recover "
            "the session store during a maintenance outage"
        ),
    )
    update_preflight = commands.add_parser(
        "preflight-update",
        help="check a staged downtime update while the incumbent still serves",
    )
    _update_target_options(update_preflight)
    model_cutover = commands.add_parser(
        "preflight-model-cutover",
        help="check a separate-root model cutover before ingress downtime",
    )
    _target_source_option(model_cutover)
    model_cutover.add_argument("--target-config", type=Path, required=True)
    commands.add_parser(
        "restore-update-catalog",
        help="reselect the prior sealed catalog during downtime recovery",
    )
    stop_gateway = commands.add_parser(
        "stop-gateway",
        help=(
            "remove and retire the gateway; without --for-update this "
            "is an emergency stop that bypasses preflight"
        ),
    )
    _update_target_options(stop_gateway)
    stop_gateway.add_argument(
        "--for-update",
        action="store_true",
        help="require and consume a current downtime preflight receipt",
    )
    stop = commands.add_parser(
        "stop-release",
        help="remove one release that the gateway does not route",
    )
    stop.add_argument(
        "--release", required=True, help="release slot name under releases/"
    )
    stop.add_argument(
        "--end-rollback",
        action="store_true",
        help=(
            "stop the previous release of the last switch; a switch back "
            "to it is no longer possible"
        ),
    )
    stop = commands.add_parser(
        "stop-inference",
        help="remove one inference project with no attached release",
    )
    stop.add_argument(
        "--inference",
        required=True,
        help="inference slot name under inference/",
    )
    stop = commands.add_parser(
        "stop-catalog",
        help=(
            "stop one catalog slot that no release, gateway binding or "
            "candidate uses; its containers, network, index data and "
            "records stay"
        ),
    )
    stop.add_argument(
        "--catalog", required=True, help="catalog slot name under catalogs/"
    )
    embedding = commands.add_parser(
        "set-catalog-embedding",
        help="stop or resume the embedding runner of an unrouted catalog",
    )
    embedding.add_argument("--catalog", required=True, help="catalog slot")
    embedding.add_argument(
        "--state", required=True, choices=("running", "stopped")
    )
    commands.add_parser(
        "check-visibility",
        help=(
            "withdraw catalogued datasets that the public source no longer "
            "shows and restore those public again; an anomaly changes "
            "nothing and exits 1"
        ),
    )
    refresh = commands.add_parser(
        "refresh-catalog",
        help=(
            "sync public metadata; when searches would change within the "
            "limits, stage a new catalog, start a release on it beside the "
            "routed one and switch the gateway; a new inference slot "
            "pauses by default and a busy product lock skips the run"
        ),
    )
    refresh.add_argument(
        "--max-missing",
        type=int,
        help="pause when more datasets disappear; default 20",
    )
    refresh.add_argument(
        "--max-changed",
        type=int,
        help="pause when more datasets change; default 200",
    )
    refresh.add_argument(
        "--inference-policy",
        choices=("shared-only", "allow-outage"),
        default="shared-only",
        help="keep the current inference slot (default) or allow an outage",
    )
    refresh.add_argument(
        "--deadline-seconds",
        type=int,
        help=(
            "pause before cutover if it cannot finish within this many "
            "seconds from the start of the refresh"
        ),
    )
    _profile_selection(refresh)
    refresh.add_argument("--max-passes", type=int, default=16)
    refresh.add_argument("--wall-seconds", type=int, default=7200)
    for name, text in (
        ("withdraw-dataset", "withdraw one catalogued dataset until restored"),
        ("restore-dataset", "return one withdrawn dataset to results"),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument("--dataset-id", required=True)
    retire_catalogs = commands.add_parser(
        "retire-catalogs", help="retire stopped, unused catalog slots"
    )
    retire_catalogs.add_argument(
        "--dry-run", action="store_true", help="show what would be retired"
    )
    commands.add_parser(
        "retire-receipts",
        help=(
            "archive finished and acknowledged failed operation receipts; "
            "refused while an operation is interrupted"
        ),
    )
    commands.add_parser(
        "retire-images",
        help=(
            "archive staged image sources that no release, inference, "
            "candidate or active pointer names; refused while an "
            "operation is interrupted"
        ),
    )
    build_images = commands.add_parser(
        "build-images",
        help=("build sealed private images or verify loaded package images"),
    )
    _package_admission_options(build_images)
    _update_staging_options(build_images)
    commands.add_parser(
        "build-catalog-images",
        help=(
            "build/reverify private catalog and admin images; never "
            "start services"
        ),
    )
    package = commands.add_parser(
        "package-product",
        help=(
            "scan source and export prepared images, metadata and "
            "pinned models"
        ),
    )
    package.add_argument("--destination", type=Path, required=True)
    package.add_argument(
        "--scanner", type=Path, required=True, help="reviewed Gitleaks binary"
    )
    package.add_argument(
        "--external-models",
        action="store_true",
        help=(
            "record required models without copying them; package is "
            "incomplete"
        ),
    )
    prepare_query = commands.add_parser(
        "prepare-query",
        help=(
            "provision query-only identities for complete private "
            "vectors; no website"
        ),
    )
    _update_staging_options(prepare_query)
    prepare = commands.add_parser(
        "prepare-index", help="prepare an isolated CPU catalog; no activation"
    )
    prepare.add_argument(
        "--catalog-revision",
        help=(
            "original catalog revision from a product package; "
            "requires compatible data recipe"
        ),
    )
    start = commands.add_parser(
        "start-index",
        help="start prepared private CPU catalog; no published ports",
    )
    start.add_argument(
        "--prebuilt-images",
        type=Path,
        help=(
            "absolute private images.json receipt; use only existing "
            "local images"
        ),
    )
    commands.add_parser(
        "vector-inputs",
        help=(
            "read the selected catalog's static vector-input digest "
            "without work"
        ),
    )
    vectors = commands.add_parser(
        "build-vectors",
        help="bounded CPU vector passes with clean checkpoints; no activation",
    )
    _update_staging_options(vectors)
    vectors.add_argument("--max-passes", type=int, default=16)
    vectors.add_argument("--wall-seconds", type=int, default=7200)
    vectors.add_argument("--expected-inputs-sha256")
    for command, description in (
        (
            "stage-catalog",
            (
                "one locked metadata/index/vector staging flow; no website "
                "or activation"
            ),
        ),
        (
            "up-private",
            (
                "first private website activation on a prepared host; no "
                "update or public ingress"
            ),
        ),
    ):
        stage = commands.add_parser(
            command,
            help=description,
            description=description,
            epilog=(
                "Pass --config /absolute/private/product.json before "
                "the command."
            ),
        )
        if command == "stage-catalog":
            _update_staging_options(stage)
            stage.add_argument("--existing-service", type=Path)
        stage.add_argument(
            "--snapshot",
            type=Path,
            help="absolute JSONL(.gz); rebuild metadata offline",
        )
        stage.add_argument(
            "--force", action="store_true", help="bypass opt-in cache TTL"
        )
        _profile_selection(stage, allow_active=command == "stage-catalog")
        stage.add_argument("--max-passes", type=int, default=16)
        stage.add_argument("--wall-seconds", type=int, default=7200)
        stage.add_argument(
            "--catalog-revision",
            help="original catalog revision from a compatible product package",
        )
    return result


def _target_source_option(parser):
    parser.add_argument(
        "--target-source",
        type=Path,
        default=ROOT,
        help="clean checkout for the target release",
    )


def _update_target_options(parser):
    _target_source_option(parser)
    parser.add_argument(
        "--target-config",
        type=Path,
        help="target configuration when it differs from --config",
    )


def _update_staging_options(parser):
    _target_source_option(parser)
    parser.add_argument(
        "--current-config",
        type=Path,
        help="admit the incumbent marker for model migration",
    )


def _staging_options(options):
    from search.operations.config import load_config

    current = getattr(options, "current_config", None)
    repo = getattr(options, "target_source", ROOT)
    fields = {} if repo == ROOT else {"repo_root": repo}
    if current is not None:
        fields["current_config"] = load_config(
            current, repo_root=ROOT, inspect_models=False
        )
    if getattr(options, "keep_failed_release", False):
        fields["keep_failed_release"] = True
    return fields


def _prebuilt_receipt(path):
    from search.operations.shared import private_io
    from search.serialization import strict_json

    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("product_image_receipt_path_invalid")
    descriptor = private_io.open_directory(path.parent)
    try:
        raw = private_io.read_file(
            descriptor, path.name, mode=0o600, max_bytes=1024**2
        )
        private_io.verify_directory(descriptor, path.parent)
    finally:
        os.close(descriptor)
    try:
        receipt = strict_json(raw)
    except RecursionError:
        raise ValueError("product_image_receipt_json_invalid") from None
    if type(receipt) is not dict:
        raise ValueError("product_image_receipt_json_invalid")
    # JSON decoder recursion limits differ between supported Python versions.
    # Bound receipt nesting explicitly before any lifecycle operation starts.
    pending = [(receipt, 1)]
    while pending:
        value, depth = pending.pop()
        if depth > 16:
            raise ValueError("product_image_receipt_json_invalid")
        children = value.values() if type(value) is dict else value
        pending.extend(
            (child, depth + 1)
            for child in children
            if type(child) in (dict, list)
        )
    return receipt


def _selected_profiles(options):
    return {
        **(
            {"profile_files": options.profile_file}
            if options.profile_file
            else {}
        ),
        **(
            {"profile_set": options.profile_set} if options.profile_set else {}
        ),
        **(
            {"profile_baseline_bundle": options.profile_baseline_bundle}
            if options.profile_baseline_bundle is not None
            else {}
        ),
    }


def _sync_report(lifecycle, config, options):
    if bool(options.baseline_bundle) != bool(options.baseline_manifest_sha256):
        raise ValueError("baseline_requires_path_and_manifest")
    baseline = (
        (options.baseline_bundle, options.baseline_manifest_sha256)
        if options.baseline_bundle
        else None
    )
    return lifecycle.sync_metadata(
        config,
        snapshot=options.snapshot,
        force=options.force,
        baseline=baseline,
        **_selected_profiles(options),
    )


def _stage_report(lifecycle, config, options):
    stage = (
        lifecycle.stage_catalog
        if options.command == "stage-catalog"
        else lifecycle.up_private
    )
    return stage(
        config,
        snapshot=options.snapshot,
        force=options.force,
        max_passes=options.max_passes,
        wall_seconds=options.wall_seconds,
        **_selected_profiles(options),
        **_staging_options(options),
        **(
            {"carry_active_profiles": True}
            if getattr(options, "carry_active_profiles", False)
            else {}
        ),
        **(
            {}
            if options.catalog_revision is None
            else {"catalog_revision": options.catalog_revision}
        ),
    )


def _refresh_report(lifecycle, config, options):
    return lifecycle.refresh_catalog(
        config,
        max_missing=options.max_missing,
        max_changed=options.max_changed,
        allow_inference_outage=options.inference_policy == "allow-outage",
        deadline_seconds=options.deadline_seconds,
        max_passes=options.max_passes,
        wall_seconds=options.wall_seconds,
        # The summary records the same closed code stderr reports.
        describe=lambda error: _failure_report(error, options.command).get(
            "error_code"
        ),
        **_selected_profiles(options),
    )


def _set_catalog_embedding_report(lifecycle, config, options):
    return lifecycle.set_catalog_embedding(
        config, slot=options.catalog, start=options.state == "running"
    )


def _retire_catalogs_report(lifecycle, config, options):
    return lifecycle.retire_catalogs(config, dry_run=options.dry_run)


_CATALOG_REPORTS = {
    "set-catalog-embedding": _set_catalog_embedding_report,
    "retire-catalogs": _retire_catalogs_report,
    "sync": _sync_report,
    "stage-catalog": _stage_report,
    "up-private": _stage_report,
    "refresh-catalog": _refresh_report,
}


def _inventory_report(config, options):
    vm = {
        "vm_tls_dir": options.vm_tls_dir,
        "vm_local_tls_dir": options.vm_local_tls_dir,
    }
    if options.command == "doctor":
        from search.operations import doctor

        return doctor.run_doctor(
            config,
            repo_root=ROOT,
            deep_verify=options.deep,
            **vm,
        )
    from search.operations import lifecycle

    return lifecycle.status(config, **vm)


def _runtime_report(options):
    from search.operations import config as product_config

    config = _load_runtime_config(product_config, options)
    if options.command in {"doctor", "status"}:
        return _inventory_report(config, options)
    from search.operations import lifecycle

    if options.command in _CATALOG_REPORTS:
        return _CATALOG_REPORTS[options.command](lifecycle, config, options)
    elif options.command in {
        "preflight-update",
        "preflight-model-cutover",
        "stop-gateway",
    }:
        return _update_report(lifecycle, config, options)
    elif options.command == "build-vectors":
        return lifecycle.build_vectors(
            config,
            max_passes=options.max_passes,
            wall_seconds=options.wall_seconds,
            expected_inputs_sha256=options.expected_inputs_sha256,
            **_staging_options(options),
        )
    elif (
        options.command == "start-index"
        and options.prebuilt_images is not None
    ):
        return lifecycle.start_index(
            config, prebuilt_images=_prebuilt_receipt(options.prebuilt_images)
        )
    elif (
        options.command == "prepare-index"
        and options.catalog_revision is not None
    ):
        return lifecycle.prepare_index(
            config, catalog_revision=options.catalog_revision
        )
    elif options.command == "package-product":
        return lifecycle.package_product(
            config,
            destination=options.destination,
            scanner=options.scanner,
            include_models=not options.external_models,
        )
    elif options.command == "stop-release":
        return lifecycle.stop_release(
            config, slot=options.release, end_rollback=options.end_rollback
        )
    elif options.command in _NAMED_TARGETS:
        action, keyword, option = _NAMED_TARGETS[options.command]
        return getattr(lifecycle, action)(
            config, **{keyword: getattr(options, option)}
        )
    actions = {
        "restore-update-catalog": lifecycle.restore_update_catalog,
        "retire-receipts": lifecycle.retire_receipts,
        "retire-images": lifecycle.retire_images,
        "check-visibility": lifecycle.check_visibility,
        "prepare-secrets": lifecycle.prepare_secrets,
        "start-inference": lifecycle.start_inference,
        "start-release": lifecycle.start_release,
        "prepare-gateway": lifecycle.prepare_gateway,
        "activate-gateway": lifecycle.activate_gateway,
        "recover-runtime": lifecycle.recover_runtime,
        "build-images": lifecycle.build_images,
        "build-catalog-images": lifecycle.build_catalog_images,
        "prepare-query": lifecycle.prepare_query,
        "prepare-index": lifecycle.prepare_index,
        "start-index": lifecycle.start_index,
        "vector-inputs": lifecycle.vector_inputs,
    }
    return actions.get(options.command, lifecycle.status)(
        config, **_staging_options(options)
    )


def _update_report(lifecycle, config, options):
    from search.operations.config import load_config

    target = options.target_config
    target_config = (
        None
        if target is None
        else load_config(
            target, repo_root=options.target_source, inspect_models=False
        )
    )
    if options.command == "preflight-update":
        return lifecycle.preflight_update(
            config,
            target_config=target_config,
            repo_root=options.target_source,
        )
    if options.command == "preflight-model-cutover":
        return lifecycle.preflight_model_cutover(
            config, target_config, repo_root=options.target_source
        )
    if options.for_update:
        return lifecycle.stop_gateway(
            config,
            for_update=True,
            target_config=target_config,
            target_source=options.target_source,
        )
    return lifecycle.stop_gateway(config)


def _load_runtime_config(product_config, options):
    if options.command in {"doctor", "status"}:
        return product_config.load_config(
            options.config, repo_root=ROOT, inspect_tls=False
        )
    if options.command == "switch-gateway":
        from search.operations.deployment.gateway.switch import (
            SwitchCheck,
            check,
        )

        with check(SwitchCheck.CONFIGURATION):
            return product_config.load_config(options.config, repo_root=ROOT)
    if options.command.startswith("stop-") or options.command in {
        "preflight-update",
        "preflight-model-cutover",
        "restore-update-catalog",
        "retire-catalogs",
        "set-catalog-embedding",
    }:
        return product_config.load_config(
            options.config,
            repo_root=getattr(options, "target_source", ROOT),
            inspect_models=False,
        )
    return product_config.load_config(
        options.config, repo_root=getattr(options, "target_source", ROOT)
    )


def _model_report(options):
    from search.operations.config import load_config

    config = load_config(options.config, repo_root=ROOT, inspect_models=False)
    if options.command == "sync-model-cache":
        if options.destination is None or config.model_volume is not None:
            from search.operations import model_volume

            return model_volume.sync(config)
        from search.operations.model_cache import sync_model_cache

        return sync_model_cache(config, options.destination)
    from search.operations.state import migrate_model_state

    target = (
        None
        if options.rollback
        else load_config(
            options.target_config, repo_root=ROOT, inspect_models=False
        )
    )
    return migrate_model_state(config, target)


def _profile_report(options):
    from search.operations.documents import batches

    if options.profile_action == "prepare":
        return batches.prepare(
            options.bundle,
            options.expected_manifest_sha256,
            options.state_root,
            options.resource_id_file,
            encoding=options.encoding,
            header_policy=options.header_policy.replace("-", "_"),
            source_root=ROOT,
        )
    elif options.profile_action == "run":
        return batches.run(
            options.bundle,
            options.state_root,
            options.expected_plan_sha256,
            max_resources=options.max_resources,
            retry_failed=options.retry_failed,
            source_root=ROOT,
        )
    elif options.profile_action == "derive":
        from search.operations.documents import derivation

        return derivation.derive(
            options.source_bundle,
            options.source_state_root,
            options.expected_source_plan_sha256,
            options.bundle,
            options.state_root,
            options.expected_plan_sha256,
            max_resources=options.max_resources,
            max_bytes=options.max_bytes,
            wall_seconds=options.wall_seconds,
            source_root=ROOT,
        )
    return batches.status(options.state_root, options.expected_plan_sha256)


def _public_entry_report(options):
    if options.command == "check-public-entry-storage":
        from search.operations.deployment.public_entry import updates

        return updates.check_public_entry_storage(options.entry_config)
    if options.command == "public-entry-mode":
        from search.operations.deployment.public_entry import updates

        return updates.public_entry_mode(
            options.entry_config, options.selection
        )
    extra = (
        (options.release_compose, options.web_image, options.web_nginx_image)
        if options.command
        in {"prepare-public-entry", "up-public-entry", "update-public-entry"}
        else ()
    )
    if options.command in {"prepare-public-entry", "up-public-entry"}:
        from search.operations.deployment.public_entry import host

        action = (
            host.prepare_public_entry
            if options.command == "prepare-public-entry"
            else host.up_public_entry
        )
    else:
        from search.operations.deployment.public_entry import updates

        action = {
            "update-public-entry": updates.update_public_entry,
            "rollback-public-entry": updates.rollback_public_entry,
        }[options.command]
    if getattr(options, "reuse_stopped_state", False):
        return action(options.entry_config, *extra, reuse_stopped_state=True)
    return action(options.entry_config, *extra)


def _provider_report(options):
    if options.command == "adopt-backend-provider":
        from search.operations.deployment.provider import adoption

        return adoption.adopt_running(
            options.control_config,
            options.bootstrap,
            expected_bootstrap_sha256=options.expected_bootstrap_sha256,
        )
    from search.operations.deployment.provider import runtime

    return runtime.verify_provider(options.control_config)


def _heartbeat_only(options):
    return options.command == "doctor" and options.heartbeat_only


def _heartbeat_report(options):
    from search.operations.heartbeat import configuration, operator

    if _heartbeat_only(options):
        config = configuration.load(options.config, repo_root=ROOT)
        heartbeat = operator.heartbeat_report(
            config, options.heartbeat_office_ssh
        )
        status = (
            "blocked" if heartbeat["configuration"] == "incomplete" else "ok"
        )
        return {"schema_version": 1, "status": status, "heartbeat": heartbeat}
    if options.heartbeat_action == "run-host":
        return operator.command(
            configuration.load(
                options.config, repo_root=ROOT, inspect_office=False
            ),
            options,
        )

    from search.operations.config import load_config

    return operator.command(
        load_config(options.config, repo_root=ROOT, inspect_models=False),
        options,
    )


def _legacy_notice_report(options):
    from search.operations.config import load_config
    from search.web import site_notice

    config = load_config(
        options.config, repo_root=ROOT, inspect_models=False, inspect_tls=False
    )
    return site_notice.command(config.state_root, options)


def _command_report(options):
    if options.command == "notice":
        return _legacy_notice_report(options)
    if options.command == "heartbeat" or _heartbeat_only(options):
        return _heartbeat_report(options)
    if options.command in PROVIDER_COMMANDS:
        return _provider_report(options)
    if options.command == "profile-resources":
        return _profile_report(options)
    if options.command in PUBLIC_COMMANDS:
        return _public_entry_report(options)
    if options.command in {"sync-model-cache", "migrate-model-state"}:
        return _model_report(options)
    if _admission_mode(options):
        from search.operations.deployment.payload import admission

        if options.command == "doctor":
            return admission.preflight(options, repo_root=ROOT)
        return admission.verify_loaded(options)
    if options.command == "restore-product":
        from search.operations.deployment.payload import (
            restore as product_restore,
        )

        return product_restore.restore_product(
            options.package,
            expected_revision=options.expected_revision,
            expected_manifest_sha256=options.expected_manifest_sha256,
            destination=options.destination,
        )
    return _runtime_report(options)


# Outcomes that change nothing yet need a person; the exit code shows them.
_ATTENTION = {"check-visibility": "anomaly", "refresh-catalog": "paused"}


def _exit_status(options, report):
    if options.command == "profile-resources":
        if options.profile_action in {"run", "derive"}:
            return {"checkpoint": 2, "partial": 1}.get(report["status"], 0)
        return 0
    if options.command in PUBLIC_COMMANDS:
        return 1 if report.get("status") == "deployment_failed" else 0
    if options.command == "restore-product":
        return 0
    if report.get("status") == "checkpoint":
        return 2
    if options.command in _ATTENTION:
        return 1 if report.get("status") == _ATTENTION[options.command] else 0
    return 1 if report.get("status") in {"blocked", "recovery_required"} else 0


def _admission_mode(options):
    return (
        options.command in {"doctor", "build-images"}
        and options.package is not None
    )


def _validate_admission_options(arguments, options):
    anchor_fields = (
        "expected_revision",
        "expected_manifest_sha256",
        "docker_socket",
    )
    limits = (
        "min_driver_version",
        "min_state_free_bytes",
        "min_docker_free_bytes",
    )
    required = anchor_fields + (limits if options.command == "doctor" else ())
    values = [getattr(options, name) for name in required]
    if options.package is None:
        if (
            any(value is not None for value in values)
            or getattr(options, "restored_source", None) is not None
        ):
            arguments.error("package admission options require --package")
        return
    if any(value is None for value in values):
        arguments.error(
            "--package requires both anchors, --docker-socket "
            "and applicable restore limits"
        )
    if options.command == "build-images":
        if options.config is not None:
            arguments.error("build-images --package does not use --config")
        return
    from search.operations.deployment.payload import admission

    if (
        admission.DRIVER_VERSION.fullmatch(options.min_driver_version) is None
        or not 0 < options.min_state_free_bytes <= 2**63 - 1
        or not 0 < options.min_docker_free_bytes <= 2**63 - 1
    ):
        arguments.error(
            "restore limits require positive byte counts "
            "and a numeric driver version"
        )


def _validate_notice_options(arguments, options):
    if options.kubeconfig is None and options.namespace is None:
        if options.config is None:
            arguments.error("notice requires --config or k3s options")
    else:
        if not options.kubeconfig or not options.namespace:
            arguments.error("k3s notice requires --kubeconfig and --namespace")
        if options.config is not None:
            arguments.error("k3s notice does not use --config")


def _validate_config_options(arguments, options):
    independent = {
        "restore-product",
        "profile-resources",
        "index-tls",
        *PUBLIC_COMMANDS,
        *PROVIDER_COMMANDS,
    }
    if options.command == "notice":
        _validate_notice_options(arguments, options)
    elif options.command in independent:
        if options.config is not None:
            arguments.error(f"{options.command} does not use --config")
    elif options.config is None and not _admission_mode(options):
        arguments.error("--config is required for runtime commands")


def _validate_options(arguments, options):
    if getattr(options, "existing_service", None) is not None:
        defaults = vars(arguments.parse_args(["stage-catalog"]))
        extras = vars(options) | {
            "existing_service": None,
            "wall_seconds": 7200,
        }
        if extras != defaults:
            arguments.error("--existing-service only accepts --wall-seconds")
        return
    if options.command in {"doctor", "build-images"}:
        _validate_admission_options(arguments, options)
    if options.command == "doctor":
        _validate_heartbeat_options(arguments, options)
    _validate_update_options(arguments, options)
    if options.command in PUBLIC_COMMANDS - {
        "rollback-public-entry",
        "public-entry-mode",
        "check-public-entry-storage",
    }:
        _validate_public_entry_options(arguments, options)
    _validate_config_options(arguments, options)
    if (
        options.command in _CATALOG_REPORTS
        and getattr(options, "profile_baseline_bundle", None) is not None
        and options.profile_set is None
    ):
        arguments.error("--profile-baseline-bundle requires --profile-set")


def _validate_heartbeat_options(arguments, options):
    if options.heartbeat_office_ssh and not options.heartbeat_only:
        arguments.error("--heartbeat-office-ssh requires --heartbeat-only")
    if options.heartbeat_only and (
        options.package is not None or options.deep
    ):
        arguments.error("--heartbeat-only uses only the product configuration")


def _validate_update_options(arguments, options):
    if options.command == "stop-gateway" and not options.for_update:
        if options.target_config is not None or options.target_source != ROOT:
            arguments.error("stop-gateway target options require --for-update")
    if _admission_mode(options) and (
        getattr(options, "current_config", None) is not None
        or getattr(options, "target_source", ROOT) != ROOT
    ):
        arguments.error("staging options require a product configuration")


def _validate_public_entry_options(arguments, options):
    pair = (options.web_image, options.web_nginx_image)
    if options.native_gateway:
        if any(pair):
            arguments.error("--native-gateway uses the active website images")
    elif not all(pair):
        arguments.error("both --web-image and --web-nginx-image are required")


def _handled_error(error):
    # Match the actual exception type, including when __class__ is forged.
    if issubclass(
        type(error),
        (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError),
    ):
        return True
    from search.catalog.errors import CatalogError

    return issubclass(type(error), CatalogError)


def _metadata_diagnostic(error, command):
    if command not in {
        "sync",
        "stage-catalog",
        "up-private",
        "refresh-catalog",
    }:
        return {}
    from search.operations.metadata.sync import known_failure_diagnostic

    return known_failure_diagnostic(error)


def _failure_outcome(error, command):
    owner = type(error).__module__
    if type(owner) is str and owner == "search.operations.deployment.cutover":
        from search.operations.deployment.cutover import RecoveryReceiptError

        if type(error) is RecoveryReceiptError:
            return error.operation_error, {"activation_performed": False}
    return error, _activation_outcome(error, command) or {}


def _release_cleanup_diagnostic(error):
    cleanup = getattr(error, "cleanup_error", None)
    if cleanup is None:
        return {}
    if isinstance(cleanup, KeyboardInterrupt):
        return {"cleanup": "interrupted"}
    cleanup, _ = _failure_outcome(cleanup, "stop-release")
    code = _operator_error_code(cleanup, "stop-release")
    if type(cleanup) is ValueError and _diagnostic_argument(cleanup) == (
        "product_source_dirty"
    ):
        code = "product_source_dirty"
    return {
        "cleanup": f"stop_release_refused:{code or 'product_operation_failed'}"
    }


def _release_failure_details(error, command, error_code):
    if command not in {"start-release", "refresh-catalog"}:
        return {}
    details = _release_cleanup_diagnostic(error)
    if error_code in {
        "release_acceptance_blocked",
        "release_acceptance_probe_failed",
    }:
        from search.operations.shared import release_diagnostics as diagnostics

        details.update(diagnostics.fields(vars(error)))
    return details


def _operation_failed(error):
    return {
        "schema_version": 1,
        "status": "failed",
        "code": "product_operation_failed",
        "error_type": type(error).__name__,
        "active_changed": False,
    }


def _failure_report(error, command):
    error, outcome = _failure_outcome(error, command)
    report = _operation_failed(error)
    report.update(outcome)
    report.update(_metadata_diagnostic(error, command))
    error_code = _operator_error_code(error, command)
    if error_code is not None:
        report["error_code"] = error_code
        if command == "restore-product":
            report["install_complete"] = False
        if error_code == "inference_recorded_slot_holds_gpu":
            report["inference_slot_to_stop"] = error.__dict__[
                "inference_slot_to_stop"
            ]
        if error_code == "catalog_projection_transport_failed":
            report.update(_projection_diagnostic(error))
        if error_code == "legacy_dual_host_state":
            report.update(_legacy_state_diagnostic(error))
    report.update(_public_entry_diagnostic(error, error_code))
    if error_code == "product_cutover_operation_started":
        report.update(_cutover_operation_diagnostic(error))
    cause_code = _cause_code(error, error_code, command)
    if cause_code is not None:
        report["cause_code"] = cause_code
    if command == "switch-gateway":
        report.update(_switch_diagnostic(error, report.get("error_code")))
    report.update(_release_failure_details(error, command, error_code))
    return report


def _cutover_operation_diagnostic(error):
    from search.operations.state import OPERATIONS

    operation = vars(error).get("interrupted_operation")
    side = vars(error).get("cutover_state")
    if (
        type(operation) is str
        and operation in OPERATIONS
        and type(side) is str
        and side in {"outgoing", "target"}
    ):
        return {"interrupted_operation": operation, "cutover_state": side}
    return {}


def _public_entry_diagnostic(error, error_code):
    if error_code == "public_entry_profile_stale":
        return {
            "remediation": (
                "Reseal with prepare-public-entry from the target checkout "
                "and restart. See "
                "docs/guide/operations.md#rerender-native-public-entry "
                "for native gateway or docs/development/PUBLIC_ACCESS.md"
                "#standalone-public-entry-reseal for standalone entry."
            )
        }
    if error_code == "public_entry_access_mode_retired":
        return {"set_fields": {"access_mode": "anonymous"}}
    if error_code != "public_entry_oidc_retired":
        return {}
    from search.operations.deployment.public_entry.profile import (
        RETIRED_FIELDS,
    )

    fields = error.__dict__.get("remove_fields")
    if type(fields) is not tuple:
        return {}
    return {
        "remove_fields": [
            name
            for name in fields
            if type(name) is str and name in RETIRED_FIELDS | {"oidc_*"}
        ]
    }


def _legacy_state_diagnostic(error):
    from search.operations import state

    name = error.__dict__.get("legacy_state_file")
    if type(name) is str and name in (
        *state.RETIRED_BINDING_MARKERS,
        state.LEGACY_BOOTSTRAP_FILE,
    ):
        return {"legacy_state_file": name}
    return {}


def _switch_diagnostic(error, error_code):
    from search.operations.deployment.gateway import recovery, switch

    if type(error) not in {
        switch.SwitchError,
        recovery.RecoveryError,
        switch.ActivationOutcomeError,
        switch.ProductLifecycleError,
        switch.ProductStateError,
        switch.ProductStorageError,
        switch.ModelIntegrityError,
    }:
        return {}
    at = error.__dict__.get("check")
    if type(at) is not switch.SwitchCheck or error_code is None:
        return {}
    step, check = at.value
    result = {"failed_step": step, "failed_check": check}
    if error_code == "gateway_switch_incompatible_boundary":
        result["recovery_guide"] = (
            "docs/guide/operations.md#rollback-with-downtime"
        )
    return result


def _projection_diagnostic(error):
    from search.operations.catalog.transport import FAILURE_KINDS

    phase = error.__dict__.get("phase")
    transport = error.__dict__.get("transport")
    if (
        type(phase) is str
        and phase in {"mapping", "update", "refresh", "verify"}
        and type(transport) is str
        and transport in FAILURE_KINDS
    ):
        return {"phase": phase, "transport": transport}
    return {}


def _cause_code(error, error_code, command):
    """Return the fixed code of the component error a summary replaced.

    ``raise ... from None`` hides the original error from tracebacks but
    keeps it as the context. A context only shows what was being handled,
    not what caused a later failure, so only a summary code may name it,
    and only the directly replaced error counts. The code must pass the
    same owner policy as a top-level error; messages never leave.
    """
    inner = error.__context__
    if error_code not in SUMMARY_CODES or inner is None:
        return None
    return _operator_error_code(inner, command)


def _print_report(report):
    print(
        json.dumps(report, ensure_ascii=False, sort_keys=True, allow_nan=False)
    )


def _run_k3s_notice(options):
    from search.operations.deployment import k3s_notice
    from search.web import site_notice

    try:
        _print_report(k3s_notice.command(options))
    except Exception as error:
        if not _handled_error(error):
            raise
        failure = _operation_failed(error)
        if type(error) is site_notice.NoticeError:
            code = _diagnostic_argument(error)
            if code in site_notice.ERROR_CODES:
                failure["error_code"] = code
        print(json.dumps(failure), file=sys.stderr)
        return 1
    return 0


def _existing_service_report(options):
    from search.operations.catalog.existing_service import stage

    return stage(
        None,
        repo_root=ROOT,
        existing_service=options.existing_service,
        wall_seconds=options.wall_seconds,
    )


def main(argv=None):
    arguments = parser()
    options = arguments.parse_args(argv)
    _validate_options(arguments, options)
    if options.command == "index-tls":
        from search.operations.deployment.k3s_tls import command

        return command(options)
    if options.command == "notice" and options.kubeconfig is not None:
        return _run_k3s_notice(options)
    try:
        report = (
            _existing_service_report(options)
            if getattr(options, "existing_service", None) is not None
            else _command_report(options)
        )
        _print_report(report)
        return _exit_status(options, report)
    except Exception as error:
        if not _handled_error(error):
            raise
        failure = _failure_report(error, options.command)
        if _admission_mode(options):
            failure["install_complete"] = False
        interrupted = failure.get("cleanup") == "interrupted"
        if interrupted:
            del failure["cleanup"]
            print("cleanup: interrupted", file=sys.stderr)
        print(json.dumps(failure), file=sys.stderr)
        return 130 if interrupted else 1
