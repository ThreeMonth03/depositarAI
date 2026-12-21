import hashlib

from search.operations.shared import private_io


def digest_record(value):
    return hashlib.sha256(private_io.canonical(value)).hexdigest()


def service_sources(role):
    return (
        ("fixture/opensearch.py",)
        if role == "opensearch-search"
        else ("fixture/fess.py",)
    )
