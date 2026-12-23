"""Export the catalog documents and manifest for the CPU shadow fixture."""

import gzip
import json

from depositarai.catalog.bundle import DOCUMENTS_NAME
from tests.support.language_fixture import language_bundle


def export_fixture():
    fixture = language_bundle()
    try:
        with gzip.open(fixture.path / DOCUMENTS_NAME, "rt") as stream:
            documents = [json.loads(line) for line in stream]
        print(
            json.dumps(
                {"manifest": fixture.manifest_sha256, "documents": documents},
                ensure_ascii=False,
            )
        )
    finally:
        fixture.close()


if __name__ == "__main__":
    export_fixture()
