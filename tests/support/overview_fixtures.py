"""Catalog records and model replies shared by the summary tests."""

import json
from types import MappingProxyType


class FakePlanner:
    """Answer every summary request with the same model output."""

    def __init__(self, *drafts, status="ok"):
        self.output, self.status, self.calls = drafts, status, []

    def generate(self, prompt, query, schema, *, think):
        self.calls.append((prompt, json.loads(query), schema, think))
        return {
            "status": self.status,
            "visible_output": json.dumps(
                {"datasets": self.output}, ensure_ascii=False
            ),
            "model_http_ms": 12.5,
        }


def draft(source, contains, match="yes"):
    """One dataset as the answer model describes it."""
    return {
        "source": source,
        "missing": "nothing",
        "names": "",
        "contains": contains,
        "match": match,
    }


def document(dataset_id, **values):
    return MappingProxyType(
        {
            "dataset_id": dataset_id,
            "title": "綠島溪流水質",
            "organization_title": "LTSER Lyudao",
            "notes": "綠島溪流的水溫與酸鹼值。",
            "resource_formats": ("CSV",),
            "tags": ("水質",),
            "resource_context": (
                {
                    "name": "水質表",
                    "format": "CSV",
                    "columns": ("pH", "水溫"),
                    "excerpt": "",
                },
            ),
            **values,
        }
    )


def conditions(start, end, file_years=()):
    return {
        "temporal": {"start": start, "end": end},
        "file_years": tuple(file_years),
    }
