"""Run a named unittest suite and report its selection and results."""

import sys
import unittest
from collections import Counter
from pathlib import Path
from typing import ClassVar


def cases(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from cases(test)
        else:
            yield test


class ProofRunner(unittest.TextTestRunner):
    """Measure the loaded suite before unittest consumes it."""

    suite: ClassVar[str]

    def run(self, test):
        selected = test.countTestCases()
        scopes = Counter()
        case_ids = set()
        for case in cases(test):
            scopes[case.__class__.__module__] += 1
            scopes[case.id().rsplit(".", 1)[0]] += 1
            case_ids.add(case.id())
        result = super().run(test)
        executed = result.testsRun
        skipped = reasonless = 0
        for case, reason in result.skipped:
            if case.id() in case_ids:
                skipped += 1
                executed -= 1
            else:
                # A skipped setup fixture suppresses all cases in its scope.
                fixture, _, scope = case.id().partition(" (")
                if fixture in {"setUpClass", "setUpModule"}:
                    skipped += scopes[scope.removesuffix(")")]
            reasonless += int(
                not isinstance(reason, str) or not reason.strip()
            )
        print(
            f"\nCI_TEST_PROOF unittest {self.suite} {selected} "
            f"{executed} {skipped} {reasonless}",
            flush=True,
        )
        return result


def main():
    # Match python -m unittest's import path for direct container entry.
    sys.path.insert(0, str(Path.cwd()))
    ProofRunner.suite = sys.argv.pop(1)
    unittest.main(module=None, testRunner=ProofRunner)


if __name__ == "__main__":
    main()
