"""Catalog records and model replies shared by the summary tests."""

import json
import unittest
from types import MappingProxyType

from depositarai.api.conversation.overview import ask as overview
from depositarai.api.conversation.overview.evidence import dataset_input
from tests.support.dataset_fixtures import IDS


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
    return {"source": source, "contains": contains, "match": match}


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


def dataset(title="綠島溪流水質", **values):
    """The catalog facts of one dataset; it lists no format or period."""
    return {
        "number": 1,
        "title": title,
        "description": "綠島溪流的水溫。Stream temperature by Lán.",
        "coverage": {"start": None, "end": None},
        "file_years": [],
        "formats": [],
        **values,
    }


def shown(
    *drafts,
    datasets=None,
    request="找水質資料",
    english=False,
    **values,
):
    items, _ = overview.checked_sentences(
        list(drafts),
        datasets or [dataset(), dataset("珊瑚礁魚類"), dataset("潮位觀測")],
        request,
        english=english,
        **values,
    )
    return items


def text(explanation, english=False, request="找水質資料", **values):
    """The one sentence shown for an explanation of one dataset."""
    [item] = shown(
        draft(1, explanation),
        datasets=[dataset(**values)],
        request=request,
        english=english,
    )
    return item["text"]


def tables(*headers):
    files = [
        {
            "format": "CSV",
            "name": f"{i}.csv",
            "columns": names,
            "excerpt": "",
        }
        for i, names in enumerate(headers)
    ]
    return dataset_input(
        1,
        document(IDS[0], resource_context=files),
        conditions(None, None),
    )


class ExplanationCase(unittest.TestCase):
    def assert_part(self, explanation, expected, record, *, english):
        """Check how much of an explanation of a record is shown."""
        with self.subTest(explanation=explanation):
            [item] = shown(
                draft(1, explanation),
                datasets=[dataset("Title", **record)],
                english=english,
            )
            lead, end = ("“Title” ", ".") if english else ("〈Title〉", "。")
            named = "“Title”."
            if not english:
                named = "〈Title〉。"
            self.assertEqual(
                f"{lead}{expected}{end}" if expected else named, item["text"]
            )
