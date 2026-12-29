"""Run unittest suites in an image without pytest and report the results."""

import sys
import unittest
from pathlib import Path


def load(name):
    """Load a test module, one class of it, or every test file of a folder."""
    loader = unittest.defaultTestLoader
    folder = Path(*name.split("."))
    if folder.is_dir():
        return loader.discover(str(folder), top_level_dir=".")
    return loader.loadTestsFromName(name)


class ProofRunner(unittest.TextTestRunner):
    """Measure the loaded suite before unittest consumes it."""

    def run_suite(self, name):
        test = load(name)
        selected = test.countTestCases()
        result = self.run(test)
        # A skipped setUpClass or setUpModule leaves its tests unexecuted
        # without counting them, so the totals then differ and CI fails.
        skipped = len(result.skipped)
        executed = max(0, result.testsRun - skipped)
        # The images run Python without a buffer. There, print() writes the end
        # of the line on its own, and the error output can come in between.
        counts = f"{selected} {executed} {skipped}"
        print(
            f"\nCI_TEST_PROOF unittest {name} {counts}\n", end="", flush=True
        )
        return result.wasSuccessful()


def main(names):
    runner = ProofRunner(verbosity=2)
    results = [runner.run_suite(name) for name in names]
    return int(not all(results))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
