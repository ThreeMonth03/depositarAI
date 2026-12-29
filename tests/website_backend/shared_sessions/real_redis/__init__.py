"""The tests that need a real Redis. One job runs them in the website's image.

That image has no pytest, so the job names this folder to unittest.
"""

from pathlib import Path


def load_tests(loader, _tests, _pattern):
    """Load every test file of this folder, so that none needs a list."""
    folder = Path(__file__).parent
    return loader.discover(str(folder), top_level_dir=str(folder.parents[3]))
