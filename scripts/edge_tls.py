#!/usr/bin/env python3
"""Operate the TLS origin and configure native and VM HTTPS proxies."""

from pathlib import Path
import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from search.operations.deployment.edge_tls_cli import main

    raise SystemExit(main())
