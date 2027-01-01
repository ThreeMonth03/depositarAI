"""Check that a search asks for the fields that its index has."""

from unittest.mock import patch

from depositarai.api.retrieval import index
from tests.api.retrieval.fixtures.index import IndexCase
from tests.support.dataset_fixtures import IDS


class LexicalFieldTests(IndexCase):
    def test_each_search_asks_only_for_the_fields_of_its_index(self):
        client = object.__new__(index.IndexClient)
        client.bundle = self.bundle
        client.by_id = self.bundle.by_id
        client.excluded = frozenset()
        words = ["title^2", "content", "important_content^2"]
        phrases = ["title^2", "important_content"]
        more = ["groups^0.5", "column_words"]
        with patch.object(client, "_checked_hits", return_value=[]) as search:
            # A refresh, and the way back to the catalog before it.
            for version, new in ((6, []), (7, more), (6, []), (None, [])):
                self.bundle.recipe_version = version
                with self.subTest(version=version):
                    client._recall("wetland birds", {}, "lexical", None)
                    query = search.call_args.args[0]["query"]["bool"]
                    [match] = query["must"]
                    match = match["multi_match"]
                    # A word that stands in two fields counts only once.
                    self.assertEqual("best_fields", match["type"])
                    self.assertEqual([*words, *new], match["fields"])
                    client.removal_examples(["wetland", "濕地"], [IDS[0]])
                    query = search.call_args.args[0]["query"]["bool"]
                    for phrase in query["should"][0]["bool"]["should"]:
                        self.assertEqual(
                            [*phrases, *new[:1]],
                            phrase["multi_match"]["fields"],
                        )
