"""Check that the planning inventory and rule registry use the same IDs."""

import re
import unittest

import pytest

from search.api.conversation.rules import RULES_BY_CONDITION
from search.operations.shared.paths import repository_root

pytestmark = [pytest.mark.integration, pytest.mark.host_search]


class RuleRegistryTests(unittest.TestCase):
    def test_inventory_and_registry_agree(self):
        root = repository_root()
        doc = root / "docs/development/CONVERSATION_PLANNING.md"
        documented = re.findall(
            r"^\| \*\*([A-Z][0-9]{2})\*\*",
            doc.read_text(encoding="utf-8"),
            re.M,
        )
        registered = [
            rule_id
            for group in RULES_BY_CONDITION.values()
            for stage in group.values()
            for rule_id in stage
        ]
        self.assertCountEqual(documented, registered)
        self.assertEqual(len(registered), len(set(registered)))
