"""Check that the installer gets the image of the base without a network."""

import sys
from unittest.mock import patch

from depositarai.operations import recipe_hash
from depositarai.operations.deployment.install import run
from depositarai.operations.image_registry import release_images

recipe_hash.published_recipes = lambda: {"conversation-api": "branch"}
with patch(
    "depositarai.operations.image_registry.urlopen", side_effect=AssertionError
):
    assert run.network._image() == sys.argv[1]
    assert release_images() == {"conversation-api": sys.argv[1]}
