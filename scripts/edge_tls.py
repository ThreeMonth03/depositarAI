#!/usr/bin/env python3
"""Configure and operate the office VM HTTPS proxy and reverse tunnel."""

import sys
from pathlib import Path

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from search.operations.deployment.edge_tls_cli import main

    raise SystemExit(main())
