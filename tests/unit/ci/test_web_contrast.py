"""Exercise the contrast gate with qualified and failing palettes."""

import io
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from scripts.ci import web_contrast

pytestmark = pytest.mark.integration


class WebContrastTests(unittest.TestCase):
    def check(self, before, after):
        with TemporaryDirectory() as directory:
            styles, map_styles = web_contrast.STYLESHEETS
            changed = Path(directory) / styles.name
            source = styles.read_text()
            self.assertIn(before, source)
            changed.write_text(source.replace(before, after, 1))
            with redirect_stdout(io.StringIO()) as output:
                status = web_contrast.main((changed, map_styles))
        return status, output.getvalue()

    def test_lowered_light_contrast_fails_without_changing_dark(self):
        status, output = self.check("--ink: #152a24;", "--ink: var(--canvas);")
        self.assertEqual(status, 1)
        self.assertIn("FAIL light --ink / --canvas", output)
        self.assertIn("1.00:1 < 4.5:1", output)
        count = len(web_contrast.PAIRS)
        self.assertIn(f"dark: {count}/{count} contrast pairs passed", output)

    def test_missing_token_fails_even_when_dark_supplies_it(self):
        status, output = self.check("--ink: #152a24;", "")
        self.assertEqual(status, 1)
        self.assertIn("missing token --ink", output)

    def test_resolves_a_chain_of_dark_overrides(self):
        tokens = web_contrast.palette(web_contrast.STYLESHEETS)["dark"]
        tokens["alias"] = "var(--map-selection)"
        self.assertEqual(web_contrast.resolve(tokens, "alias"), "a0dfbf")
