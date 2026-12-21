"""Record Docker arguments for the lint-loop test."""

import json
import os
import sys
from pathlib import Path

arguments = sys.argv[1:]
with Path(os.environ["DEPOSITAR_LINT_TEST_LOG"]).open("a") as log:
    log.write(json.dumps(arguments) + "\n")
failure = os.environ.get("DEPOSITAR_LINT_TEST_FAILURE", "")
if (
    "ruff" in arguments
    and failure in {"check", "format"}
    and arguments[arguments.index("ruff") + 1] == failure
):
    sys.exit(23)
