"""Check what the types for the browser can't say.

web/src/generated has all fields of the replies, and web-contract.sh --check
compares them.
"""

import unittest

from pydantic import ValidationError

from depositarai.website_backend.public_models import PublicConditionIds


class PublicModelTests(unittest.TestCase):
    def test_condition_id_can_be_omitted_but_cannot_be_null(self):
        model = PublicConditionIds.model_validate({})
        self.assertEqual({}, model.model_dump(mode="json", exclude_unset=True))
        with self.assertRaises(ValidationError):
            PublicConditionIds.model_validate({"time": None})
