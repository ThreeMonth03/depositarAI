"""The analyzer dictionaries match their recorded checksums."""

import hashlib

from depositarai.operations.shared.paths import repository_root


def test_dictionary_files_match_their_recorded_checksums():
    dictionary = repository_root() / "deploy/config/opensearch/dictionary"
    recorded = {}
    for line in (dictionary / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split("  ", 1)
        recorded[name] = digest
    assert recorded == {
        path.relative_to(dictionary).as_posix(): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in dictionary.rglob("*.txt")
    }
