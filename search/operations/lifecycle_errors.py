"""Closed diagnostics for product lifecycle commands.

The CLI reports these codes verbatim; they never carry state bytes, paths or
Docker output.
"""

ERROR_CODES = frozenset(
    {
        "product_invocation_source_changed",
        "product_candidate_invalid",
        "product_candidate_path_invalid",
        "product_candidate_identity_mismatch",
        "product_index_candidate_changed_prepare_required",
        "product_stage_vector_outcome_invalid",
        "product_stage_vector_outcome_unverified",
        "catalog_vector_budget_invalid",
        "product_release_candidate_source_changed",
        "product_gateway_candidate_source_changed",
        "product_gateway_activation_result_invalid",
        "product_query_preparation_not_verified",
        "product_stage_catalog_hint_invalid",
        "product_active_profile_origin_unverified",
        "product_runtime_epoch_invalid",
        "product_inference_candidate_invalid",
        "product_refresh_limits_invalid",
        "product_refresh_deadline_invalid",
        "product_refresh_targets_invalid",
        "product_release_catalog_invalid",
        "product_cutover_requires_separate_roots",
        "product_cutover_session_project_shared",
        "product_cutover_session_network_collision",
        "product_cutover_runtime_project_in_use",
        "product_cutover_pending_candidate",
        "product_cutover_operation_started",
        "product_cutover_model_volume_in_use",
        "product_cutover_staged_embedding_running",
        "product_cutover_target_catalog_unready",
        "product_cutover_edge_tls_unready",
    }
)


class ProductLifecycleError(ValueError):
    """A product lifecycle invariant failed; ``args[0]`` is a closed code."""

    def __init__(
        self, code, *, interrupted_operation=None, cutover_state=None
    ):
        super().__init__(code)
        self.interrupted_operation = interrupted_operation
        self.cutover_state = cutover_state
