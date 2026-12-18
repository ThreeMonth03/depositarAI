#!/usr/bin/env python3
import json
import os
import sys

if sys.argv[1:] == ["version"]:
    print(os.environ.get("TEST_SCANNER_VERSION", "8.30.1"))
    sys.exit(0)
with open(os.environ["TEST_SCAN_LOG"], "w") as output:
    ignore = sys.argv[sys.argv.index("--gitleaks-ignore-path") + 1]
    with open(ignore) as ignored:
        ignore_contents = ignored.read()
    json.dump(
        {
            "argv": sys.argv[1:],
            "env_keys": list(os.environ),
            "ignore": ignore_contents,
        },
        output,
    )
sys.exit(int(os.environ.get("TEST_SCAN_STATUS", "0")))
