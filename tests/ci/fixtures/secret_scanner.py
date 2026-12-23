#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

if sys.argv[1:] == ["version"]:
    print(os.environ["TEST_SCANNER_VERSION"])
    sys.exit(0)
with Path(os.environ["TEST_SCAN_LOG"]).open("w") as output:
    ignore = sys.argv[sys.argv.index("--gitleaks-ignore-path") + 1]
    json.dump(
        {
            "argv": sys.argv[1:],
            "env_keys": list(os.environ),
            "ignore": Path(ignore).read_text(),
        },
        output,
    )
sys.exit(int(os.environ.get("TEST_SCAN_STATUS", "0")))
