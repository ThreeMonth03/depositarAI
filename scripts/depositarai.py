#!/usr/bin/env python3
"""Launch the product operations CLI from a source checkout."""

import sys
from pathlib import Path

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from depositarai.operations.cli import main

    raise SystemExit(main())
