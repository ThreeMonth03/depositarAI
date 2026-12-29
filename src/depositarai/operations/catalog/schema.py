"""Explicit OpenSearch recipe for the sealed catalog."""

from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from depositarai import private_io
from depositarai.catalog import policy, search_terms, spatial
from depositarai.catalog.embedding import DIMENSIONS
from depositarai.conditions import index_fields as filters
from depositarai.serialization import mutable_json

DICTIONARY = "dictionary/"
TEXT = {
    "type": "text",
    "analyzer": "standard_analyzer",
    "search_analyzer": "standard_search_analyzer",
}
# A word counts more in one of these than in the long content.
LEXICAL_FIELDS = ("groups", "column_words")
GENERATED_SETTINGS = frozenset(
    {"creation_date", "provided_name", "uuid", "version.created"}
)


def lexical_values(document: Mapping[str, Any]):
    return {
        "groups": list(document["groups"]),
        "column_words": search_terms.column_search_text(
            document["resource_context"]
        ),
    }


def spatial_values(metadata: Mapping[str, Any]):
    extent = metadata.get("extent", spatial.UNKNOWN)
    shape = extent.get("shape")
    codes = extent.get("codes")
    return {
        spatial.PROVENANCE: extent["provenance"],
        **({spatial.FIELD: mutable_json(shape)} if shape else {}),
        **({spatial.TOWNSHIPS: list(codes)} if codes else {}),
    }


def index_definition():
    """Build the settings and strict mapping for one physical catalog."""
    common = [
        "asciifolding",
        "alphanum_word_filter",
        "lowercase",
        "cjk_bigram",
    ]
    english = [
        "stopword_en_filter",
        "english_keywords",
        "english_override",
        "stemmer_en_filter",
    ]
    standard = {
        "type": "custom",
        "char_filter": ["mapping_filter", "twd_number"],
        "tokenizer": "standard",
    }
    analysis = {
        "analyzer": {
            "minhash_analyzer": {
                **standard,
                "char_filter": ["mapping_ja_filter"],
                "filter": common + english + ["minhash_filter"],
            },
            "standard_analyzer": {**standard, "filter": common + english},
            "standard_search_analyzer": {
                **standard,
                "filter": common + ["synonym_filter"] + english,
            },
        },
        "char_filter": {
            "mapping_filter": {
                "type": "mapping",
                "mappings_path": DICTIONARY + "mapping.txt",
            },
            # The literal query has already turned a hyphen into a space.
            "twd_number": {
                "type": "pattern_replace",
                "pattern": r"(?<![A-Za-z0-9_])TWD[ -]97(?![A-Za-z0-9_])",
                "replacement": "TWD97",
            },
            "mapping_ja_filter": {
                "type": "mapping",
                "mappings_path": DICTIONARY + "ja/mapping.txt",
            },
        },
        "filter": {
            "minhash_filter": {
                "type": "minhash",
                "seed": 1,
                "bit": 2,
                "size": 64,
            },
            "alphanum_word_filter": {
                "type": "alphanum_word",
                "max_token_length": 20,
            },
            "synonym_filter": {
                "type": "synonym_graph",
                "synonyms_path": DICTIONARY + "synonym.txt",
            },
            "stopword_en_filter": {
                "type": "stop",
                "stopwords_path": DICTIONARY + "en/stopwords.txt",
            },
            "english_keywords": {
                "type": "keyword_marker",
                "keywords_path": DICTIONARY + "en/protwords.txt",
            },
            "english_override": {
                "type": "stemmer_override",
                "rules_path": DICTIONARY + "en/stemmer_override.txt",
            },
            "stemmer_en_filter": {"type": "stemmer", "name": "english"},
        },
    }
    vector = {
        "type": "knn_vector",
        "dimension": DIMENSIONS,
        "method": {
            "name": "hnsw",
            "engine": "lucene",
            "space_type": "cosinesimil",
            "parameters": {"m": 16, "ef_construction": 100},
        },
    }
    properties: dict[str, dict[str, object]] = {
        field: {"type": "keyword"}
        for field in (
            "dataset_id",
            "url",
            "role",
            "label",
            "virtual_host",
            "depositar_document_sha256",
            "depositar_bundle_id",
            "content_chunk_status",
        )
    }
    properties.update(
        {
            field: {**TEXT, "term_vector": "with_positions_offsets"}
            for field in ("title", "content", "important_content")
        }
    )
    properties.update({field: dict(TEXT) for field in LEXICAL_FIELDS})
    properties["content"]["copy_to"] = ["content_minhash_bits"]
    properties["content_minhash_bits"] = {
        "type": "minhash",
        "bit_string": True,
        "minhash_analyzer": "minhash_analyzer",
    }
    properties.update(filters.mapping()["properties"])
    properties[spatial.FIELD] = {"type": "geo_shape"}
    properties[spatial.PROVENANCE] = {"type": "keyword"}
    properties[spatial.TOWNSHIPS] = {"type": "keyword"}
    properties[spatial.INFERRED_COUNTY] = {"type": "keyword"}
    properties.update(
        resource_context={"type": "object", "enabled": False},
        depositar_embedding_reused={"type": "boolean", "index": False},
        **{
            filters.VECTOR_PATH: {
                "type": "nested",
                "properties": {"vector": vector},
            }
        },
    )
    return {
        "settings": {
            "index": {
                "knn": True,
                "knn.derived_source.enabled": False,
                "merge.policy.floor_segment": "16mb",
                "merge.policy.max_merge_at_once": 30,
                "codec": "default",
                "refresh_interval": "1s",
                "number_of_shards": 1,
                "number_of_replicas": 0,
                "auto_expand_replicas": "0-0",
                "max_result_window": policy.MAX_DOCUMENTS,
            },
            "analysis": analysis,
        },
        "mappings": {"dynamic": "strict", "properties": properties},
    }


def _settings(value: Mapping[str, Any], prefix: str = ""):
    # OpenSearch returns settings as strings, even for numeric and bool
    # values. It may group dotted paths into objects.
    flattened = {}
    for key, item in value.items():
        path = prefix + key
        if type(item) is dict:
            entries = _settings(item, path + ".")
        else:
            entries = {
                path: [_setting(entry) for entry in item]
                if type(item) is list
                else _setting(item)
            }
        if not entries or flattened.keys() & entries.keys():
            raise ValueError("catalog_index_settings_invalid")
        flattened.update(entries)
    return flattened


def _setting(value: Any):
    return str(value).lower() if type(value) is bool else str(value)


def _effective_mapping(mapping: dict[str, Any]):
    mapping = deepcopy(mapping)
    properties = mapping["properties"]
    for field in (filters.FIELD, "resource_context"):
        properties[field].setdefault("type", "object")
    # CodeLibs MinHash serializes its absent copy targets as an empty list.
    properties["content_minhash_bits"].setdefault("copy_bits_to", [])
    return private_io.canonical(mapping)


def matches(definition: Mapping[str, Any], observed: Mapping[str, Any]):
    """Compare the effective mapping and the sealed index settings."""
    try:
        mappings = _effective_mapping(observed["mappings"])
        actual = _settings(observed["settings"]["index"])
    except (KeyError, TypeError, AttributeError, ValueError):
        return False
    expected = _settings(definition["settings"]["index"])
    expected.update(_settings(definition["settings"]["analysis"], "analysis."))
    # The Get Index response can include the document replication default.
    actual.setdefault("replication.type", "DOCUMENT")
    expected.setdefault("replication.type", "DOCUMENT")
    return (
        mappings == _effective_mapping(definition["mappings"])
        and {
            key: value
            for key, value in actual.items()
            if key not in GENERATED_SETTINGS
        }
        == expected
    )
