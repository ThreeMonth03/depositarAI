"""File descriptions and their provenance in a sealed catalog."""

from typing import Any

RESOURCE_UUID = "00000000-0000-4000-8000-000000000003"


def resource_enrichment(
    *,
    kind: str = "CSV",
    columns: list[str] | None = None,
    text: str = "",
    resource_id: str = RESOURCE_UUID,
) -> dict[str, Any]:
    columns = (
        ["observation_time", "rainfall_mm"] if columns is None else columns
    )
    index_text = " ".join(columns) if kind == "CSV" else text
    return with_provenance(
        {
            "resource_id": resource_id,
            "name": "measurements.%s" % kind.lower(),
            "format": kind,
            "url": "https://data.depositar.io/dataset/dataset-one/resource/"
            + resource_id,
            "columns": columns if kind == "CSV" else [],
            "excerpt": "" if kind == "CSV" else index_text[:320],
        },
        index_text=index_text,
        acquired_at=1_800_000_000,
    )


def with_provenance(context, *, index_text, acquired_at=100, truncated=False):
    """Attach the private provenance of an extracted file."""
    return {
        "context": context,
        "index_text": index_text,
        "profile_sha256": "a" * 64,
        "source_manifest_sha256": "b" * 64,
        "content_sha256": "c" * 64,
        "extractor_image_id": "sha256:" + "d" * 64,
        "extractor_source_sha256": "e" * 64,
        "acquired_at": acquired_at,
        "truncated": truncated,
    }
