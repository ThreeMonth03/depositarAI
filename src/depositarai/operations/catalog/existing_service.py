"""Stage a catalog in a pre-provisioned service using the shared writer."""

from depositarai.operations.catalog import backend, vectors


def stage(*, repo_root, existing_service, wall_seconds):
    """Produce the stage receipt for the existing-service writer path."""
    context = backend.prepare(
        repo_root=repo_root, existing_service=existing_service
    )
    result = vectors.build(context, wall_seconds=wall_seconds)
    result.update(
        operation="stage-catalog", source_revision=result["revision"]
    )
    return result
