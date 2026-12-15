"""List and verify the production API image payload."""

import json
import sys
from pathlib import Path


def collect():
    print(
        json.dumps(
            sorted(
                str(path)
                for root in (Path("/app"), Path("/tmp"))
                for path in root.rglob("*")
                if path.is_symlink() or not path.is_dir()
            )
        )
    )


def verify():
    from search.operations.deployment.source_bundle import RECIPES

    locks = {
        "search/api/requirements.lock": "/tmp/api.lock",
        "search/api/requirements-haystack.lock": "/tmp/haystack.lock",
    }
    expected = {
        locks.get(path, "/app/" + path)
        for path in RECIPES["conversation-api"]["inputs"]
    }
    actual = set(json.load(sys.stdin))
    if actual != expected:
        missing = sorted(expected - actual)
        extra = sorted(actual - expected)
        raise SystemExit(
            f"production payload differs: missing={missing}, extra={extra}"
        )
    print(f"production payload matched: {len(actual)} paths")


if __name__ == "__main__":
    {"collect": collect, "verify": verify}[sys.argv[1]]()
