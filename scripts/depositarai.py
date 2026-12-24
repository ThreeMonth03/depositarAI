#!/usr/bin/env python3
"""Launch the product operations CLI from a source checkout."""

import sys
from pathlib import Path

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    source = Path(__file__).resolve().parents[1] / "src"
    # Operators and timers start this file from any folder, without an install.
    sys.path.insert(0, str(source))  # noqa: TID251
    from depositarai.operations.cli import main

    raise SystemExit(main())
