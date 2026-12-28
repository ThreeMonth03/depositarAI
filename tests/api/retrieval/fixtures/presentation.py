import unittest

from depositarai.api.retrieval.card_fields import validate_card_presentation
from depositarai.api.retrieval.card_presentation import card_presentation


class CardPresentationFixture(unittest.TestCase):
    def setUp(self):
        self.document = {
            "title": "河口資料",
            "notes": " 河口資料。 ",
            "organization_id": "organization-a",
            "organization_title": "資料中心",
            "metadata_modified": "2026-12-13",
            "resource_context": [{"columns": ["日期", "水位"], "excerpt": ""}],
        }
        self.metadata = {"resources": [], "remarks": "", "process_step": ""}
        self.coverage = {"start": None, "end": None, "status": "absent"}

    def presentation(self):
        return validate_card_presentation(
            card_presentation(self.document, self.metadata, self.coverage)
        )
