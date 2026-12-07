#!/usr/bin/env python3
"""Operate the edge TLS origin and render a direct or SSH reverse VM proxy."""

from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from search.operations.deployment.edge_tls import main

    raise SystemExit(main())
