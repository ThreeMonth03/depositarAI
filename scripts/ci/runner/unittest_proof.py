"""Run unittest suites in an image without pytest and report the results."""

import sys
import unittest
from pathlib import Path


class ProofRunner(unittest.TextTestRunner):
    """Measure the loaded suite before unittest consumes it."""

    def run_suite(self, name):
        test = unittest.defaultTestLoader.loadTestsFromName(name)
        selected = test.countTestCases()
        result = self.run(test)
        # A skipped setUpClass or setUpModule leaves its tests unexecuted
        # without counting them, so the totals then differ and CI fails.
        skipped = len(result.skipped)
        executed = max(0, result.testsRun - skipped)
        print(
            f"\nCI_TEST_PROOF unittest {name} {selected} {executed} {skipped}",
            flush=True,
        )
        return result.wasSuccessful()


def main(names):
    # Match python -m unittest's import path for direct container entry.
    sys.path.insert(0, str(Path.cwd()))
    runner = ProofRunner(verbosity=2)
    results = [runner.run_suite(name) for name in names]
    return int(not all(results))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
