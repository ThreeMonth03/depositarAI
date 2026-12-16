#!/usr/bin/env python3
"""Package or restore committed source through the isolated CI launcher."""

import sys
from pathlib import Path

if __name__ == "__main__":
    # The shell launchers use Python isolated mode with site disabled.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from search.operations.shared.source_artifact import main

    raise SystemExit(main())
