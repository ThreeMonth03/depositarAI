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


def test_chemical_symbols_survive_lowercasing_and_stop_filter():
    words = repository_root() / "deploy/config/opensearch/dictionary"
    stop = set((words / "en/stopwords.txt").read_text().splitlines())
    assert stop.isdisjoint({"as", "in", "no"})
    assert {"a", "the", "of", "and"} <= stop


def test_the_cards_and_the_index_leave_out_the_same_words():
    root = repository_root()
    index = root / "deploy/config/opensearch/dictionary/en/stopwords.txt"
    cards = root / "src/depositarai/words/en/stopwords.txt"

    def words(path):
        return [
            line
            for line in path.read_text().splitlines()
            if line and not line.startswith("#")
        ]

    assert words(cards) == words(index)
