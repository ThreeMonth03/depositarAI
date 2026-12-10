#!/usr/bin/env python3
"""Compare one sealed bundle across three isolated, query-ready indexes."""

import argparse
import json
import re
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from search.catalog.bundle import CatalogBundle  # noqa: E402
from search.catalog.index_name import (  # noqa: E402
    LEGACY_INDEX,
    catalog_index,
    valid_catalog_index,
)
from search.operations.catalog import chunks, projection  # noqa: E402
from search.operations.catalog.transport import OpenSearchClient  # noqa: E402
from search.planning import index_filters as filters  # noqa: E402


TEXT = ("title", "content", "important_content")
SAMPLES = (
    "水質監測資料，臺北市 ２０２６ 年。PM2.5",
    "CAFÉ, running studies, naïve; UTF-8 and ABC123.",
    "客語語料と北京市のオープンデータ",
)


def require(condition):
    if not condition:
        raise ValueError("catalog parity mismatch")


def open_index(settings, expected, deadline):
    name = settings["index"]
    require(valid_catalog_index(name))
    if expected is None:
        require(re.fullmatch(LEGACY_INDEX, name) is not None)
    else:
        require(name == expected)
    peer = settings["peer"]
    ca = Path(settings["ca_file"]).read_bytes()
    password = Path(settings["password_file"]).read_text().strip()

    def client():
        return OpenSearchClient(peer, ca, password, deadline=deadline)

    return client, "/" + name


def rows(client, index, count):
    anchor = None
    for offset in range(0, count, 8):
        body = {
            "size": min(8, count - offset),
            "track_total_hits": True,
            "sort": [{"url": "asc"}],
            "_source": [
                *projection.SOURCE_FIELDS,
                *TEXT,
                "depositar_embedding_reused",
            ],
            "query": {"match_all": {}},
        }
        if anchor is not None:
            body["search_after"] = anchor
        result = projection._ok(client(), "POST", index + "/_search", body)
        projection.require_complete_shards(result)
        hits = result["hits"]
        require(
            result["timed_out"] is False
            and hits["total"] == {"relation": "eq", "value": count}
            and len(hits["hits"]) == body["size"]
        )
        for row in hits["hits"]:
            require(row["_index"] == index[1:])
            yield row
        anchor = hits["hits"][-1]["sort"]


def compare_vectors(original, candidate, text):
    base = chunks.validate(
        original["content"], original[filters.VECTOR_PATH], text
    )
    new = chunks.validate(
        candidate["content"], candidate[filters.VECTOR_PATH], text
    )
    require(base["content"] == new["content"])
    maximum = 0.0
    for one, two in zip(
        base[filters.VECTOR_PATH], new[filters.VECTOR_PATH], strict=True
    ):
        for left, right in zip(one["vector"], two["vector"], strict=True):
            difference = abs(left - right)
            require(difference <= 1e-6 + 1e-5 * max(abs(left), abs(right)))
            maximum = max(maximum, difference)
    return maximum


def analyzers(client, index):
    mapping = projection._ok(client, "GET", index + "/_mapping")
    properties = mapping[index[1:]]["mappings"]["properties"]
    settings = [
        {
            key: properties[field][key]
            for key in ("analyzer", "search_analyzer", "term_vector", "type")
        }
        for field in TEXT
    ]
    tokens = [
        projection._ok(
            client, "POST", index + "/_analyze", {key: value, "text": text}
        )["tokens"]
        for text in SAMPLES
        for key, value in (
            *(("field", field) for field in TEXT),
            ("analyzer", "standard_search_analyzer"),
        )
    ]
    return settings, tokens


def compare(settings, bundle):
    count, index = len(bundle.documents), catalog_index(bundle.bundle_id)
    deadline = time.monotonic() + 3600
    old, reused, fresh = (
        open_index(settings[role], index if role != "old" else None, deadline)
        for role in ("old", "reused", "fresh")
    )
    fingerprints = [
        analyzers(client(), path) for client, path in (old, reused, fresh)
    ]
    require(fingerprints[0] == fingerprints[1] == fingerprints[2])
    maximum = 0.0
    reused_count = 0
    expected = sorted(bundle.documents, key=lambda row: row["url"])
    for document, *trio in zip(
        expected,
        *(rows(*source, count) for source in (old, reused, fresh)),
        strict=True,
    ):
        identity = document["dataset_id"]
        original, *candidates = (row["_source"] for row in trio)
        require(
            original["dataset_id"] == identity
            and original["url"] == document["url"]
        )
        for row, candidate in zip(trio[1:], candidates, strict=True):
            require(row["_id"] == identity)
            fields = set(projection.SOURCE_FIELDS) - {
                filters.VECTOR_PATH
            } | set(TEXT)
            require(all(original[key] == candidate[key] for key in fields))
            maximum = max(
                maximum,
                compare_vectors(original, candidate, document["content"]),
            )
        require(candidates[1]["depositar_embedding_reused"] is False)
        reused_count += candidates[0]["depositar_embedding_reused"] is True
    require(reused_count > 0)
    return {
        "status": "parity-passed",
        "bundle_id": bundle.bundle_id,
        "manifest_sha256": bundle.manifest_sha256,
        "document_count": count,
        "reused_documents": reused_count,
        "fresh_computed_documents": count,
        "max_abs_vector_delta": maximum,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("settings", type=Path)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("manifest_sha256")
    args = parser.parse_args()
    try:
        bundle = CatalogBundle.load(
            args.bundle, expected_manifest_sha256=args.manifest_sha256
        )
        result = compare(json.loads(args.settings.read_bytes()), bundle)
    except (ValueError, RuntimeError, OSError, TypeError, KeyError):
        print(json.dumps({"status": "parity-failed"}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
