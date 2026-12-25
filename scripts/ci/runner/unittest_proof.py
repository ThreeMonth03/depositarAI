"""Run unittest suites in an image without pytest and report the results."""

import sys
import unittest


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
