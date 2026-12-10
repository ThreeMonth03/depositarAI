"""Explicit OpenSearch recipe for the sealed catalog."""

from search.catalog.embedding import DIMENSIONS
from search.planning import index_filters as filters


DICTIONARY = "dictionary/"
TEXT = {
    "type": "text",
    "analyzer": "standard_analyzer",
    "search_analyzer": "standard_search_analyzer",
    "term_vector": "with_positions_offsets",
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
        "char_filter": ["mapping_filter"],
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
    properties = {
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
            field: dict(TEXT)
            for field in ("title", "content", "important_content")
        }
    )
    properties["content"]["copy_to"] = ["content_minhash_bits"]
    properties["content_minhash_bits"] = {
        "type": "minhash",
        "bit_string": True,
        "minhash_analyzer": "minhash_analyzer",
    }
    properties.update(filters.mapping()["properties"])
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
                "max_result_window": 10000,
            },
            "analysis": analysis,
        },
        "mappings": {"dynamic": "strict", "properties": properties},
    }


def _settings(value, prefix=""):
    # OpenSearch returns settings as strings, even for numeric and bool
    # values. It may group dotted paths into objects.
    flattened = {}
    for key, item in value.items():
        path = prefix + key
        if type(item) is dict:
            flattened.update(_settings(item, path + "."))
        else:
            flattened[path] = (
                [_setting(entry) for entry in item]
                if type(item) is list
                else _setting(item)
            )
    return flattened


def _setting(value):
    return str(value).lower() if type(value) is bool else str(value)


def matches(definition, observed):
    """Compare the effective mapping and the sealed index settings."""
    from copy import deepcopy

    from search.operations.shared import private_io

    try:
        mappings = deepcopy(observed["mappings"])
        for field in (filters.FIELD, "resource_context"):
            mappings["properties"][field].setdefault("type", "object")
        actual = _settings(observed["settings"]["index"])
    except (KeyError, TypeError, AttributeError):
        return False
    expected = _settings(definition["settings"]["index"])
    expected.update(_settings(definition["settings"]["analysis"], "analysis."))
    return (
        private_io.canonical(mappings)
        == private_io.canonical(definition["mappings"])
        and {
            key: value
            for key, value in actual.items()
            if key in expected or key.startswith(("analysis.", "similarity."))
        }
        == expected
    )
