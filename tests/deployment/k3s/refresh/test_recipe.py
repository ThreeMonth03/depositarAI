"""The night after the program has a new recipe, and the way back."""

from unittest.mock import patch

from depositarai.catalog import policy
from depositarai.catalog.build import identity
from depositarai.operations.catalog import schema
from depositarai.operations.deployment.refresh import (
    preflight as refresh_preflight,
)

from .stand_in_site import EXTENT_A, RefreshFixture


class NewRecipeTests(RefreshFixture):
    """The site has a catalog of recipe 6, and the program a newer one."""

    seed_producer = policy.recipe_source_identity(6)

    def prepare_rows(self):
        super().prepare_rows()
        # Only here does the new recipe change the text for the vectors.
        self.rows[1] |= {"title": "夢幻湖", "notes": "採樣地點：龍崎區。"}
        self.rows[2]["groups"] = [{"title": "Wetlands"}]

    def build_seed(self):
        with patch.object(identity, "RECIPE_VERSION", 6):
            super().build_seed()
        for name in schema.LEXICAL_FIELDS:
            del self.seed.definition["mappings"]["properties"][name]
            for document in self.seed.documents.values():
                del document[name]

    def test_the_old_catalog_works_until_the_night_and_after_a_return(self):
        self.assertEqual(6, self.bundle.recipe_version)
        self.assertEqual("checked", self.check_public()["status"])

        self.extent(EXTENT_A)
        self.set_window()
        code, result = self.run_cli()
        self.assertEqual((0, "refreshed"), (code, result["status"]))
        self.assertEqual(identity.RECIPE_VERSION, self.bundle.recipe_version)
        self.assertEqual(1, len(self.embedding_inputs))
        self.assertEqual(len(self.rows) - 1, result["reused_documents"])
        active = self.state()["active"]
        index = self.indexes[refresh_preflight.catalog_index_name(active)]
        stored = index.documents[self.rows[2]["id"]]
        self.assertEqual(["Wetlands"], stored["groups"])

        code, result = self.run_cli("--use-previous")
        self.assertEqual((0, "restored"), (code, result["status"]))
        self.assertEqual("seed", self.routed)
        self.assertEqual("checked", self.check_public()["status"])
