import hashlib
import os
import runpy
import sys
from pathlib import Path


def main():
    root = Path(sys.argv[1])
    sys.path.insert(0, str(root))
    from search.operations.deployment.candidate import controller

    controller.QUERY_INPUT_SECONDS = 0.2

    def checked(config, operation, *, source, text, batch_identity):
        assert config == "/fixture/product.json"
        assert (
            operation == "query" and source is None and batch_identity is False
        )
        assert text not in "\0".join(sys.argv)
        assert all(
            text not in item for pair in os.environ.items() for item in pair
        )
        return {
            "status": "accepted",
            "query_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        }

    controller.operate = checked
    launcher = root / "scripts/share_search_backend.py"
    sys.argv = [
        str(launcher),
        "--config",
        "/fixture/product.json",
        "query",
        "--stdin",
    ]
    runpy.run_path(str(launcher), run_name="__main__")


if __name__ == "__main__":
    main()
