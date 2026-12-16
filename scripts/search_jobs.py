#!/usr/bin/env python3
"""Submit or inspect fixed jobs through the account's private Pueue queue."""

import sys
from pathlib import Path

# The pinned queue launcher runs this file with Python site disabled.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from search.operations.jobs.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
