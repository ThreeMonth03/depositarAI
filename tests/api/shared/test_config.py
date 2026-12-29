"""The API reads its settings from the environment and names a wrong one."""

import unittest
from unittest.mock import patch

from depositarai.api.shared.config import Settings
from depositarai.eligibility import CONTAINER_ROOT


class SettingsTests(unittest.TestCase):
    def settings(self, **variables):
        variables = {"SEARCH_API_MANIFEST_SHA256": "b" * 64, **variables}
        with patch.dict("os.environ", variables, clear=True):
            return Settings.from_environment()

    def test_numbers_come_from_their_variables(self):
        settings = self.settings(
            SEARCH_API_RERANK_CANDIDATES="20",
            SEARCH_API_RERANKER_COPIES="2",
            SEARCH_API_TURN_SLOTS="4",
            SEARCH_API_ANSWER_SLOTS="2",
        )
        self.assertEqual(20, settings.rerank_candidates)
        self.assertEqual(2, settings.reranker_copies)
        self.assertEqual(
            (4, 1, 2),
            (settings.turn_slots, settings.scope_slots, settings.answer_slots),
        )

    def test_release_defaults_and_explicit_reranking(self):
        defaults = self.settings()
        self.assertFalse(defaults.rerank_enabled)
        self.assertEqual(1, defaults.reranker_copies)
        self.assertEqual(defaults.rerank_candidates, 10)
        self.assertEqual(defaults.eligibility_root, CONTAINER_ROOT)
        enabled = self.settings(SEARCH_API_RERANK_ENABLED="1")
        self.assertTrue(enabled.rerank_enabled)

    def test_a_wrong_variable_is_named_without_its_text(self):
        number = "expected a whole number from 1 to "
        for name, value, message in (
            ("SEARCH_API_TURN_SLOTS", "5", number + "4, found 5"),
            ("SEARCH_API_TURN_SLOTS", "0", number + "4, found 0"),
            ("SEARCH_API_SCOPE_SLOTS", "3", number + "2, found 3"),
            ("SEARCH_API_ANSWER_SLOTS", "geheim", number + "2, found text"),
            ("SEARCH_API_ANSWER_SLOTS", "", number + "2, found text"),
            ("SEARCH_API_RERANK_CANDIDATES", "21", number + "20, found 21"),
            ("SEARCH_API_RERANK_CANDIDATES", "05", number + "20, found .*"),
            ("SEARCH_API_RERANKER_COPIES", "3", number + "2, found 3"),
            ("SEARCH_API_RERANK_ENABLED", "geheim", "expected 0 or 1"),
            ("SEARCH_API_MANIFEST_SHA256", "geheim", "expected 64 .* 0-9a-f"),
            ("SOURCE_REVISION", "geheim", "expected development or 40 .*"),
            ("SOURCE_REVISION", "a" * 41, "expected development or 40 .*"),
        ):
            with (
                self.subTest(name=name, value=value),
                self.assertRaisesRegex(ValueError, f"^{name}: {message}$"),
            ):
                self.settings(**{name: value})
