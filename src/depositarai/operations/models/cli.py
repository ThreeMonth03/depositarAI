"""Stage pinned Ollama blobs, or copy and verify the two API models.

Fetch uses checked-in manifests and a local scope GGUF, and can resume in a
private staging directory.
Copy requires a new destination and records the verified model inventory.
"""

import argparse
import json
from pathlib import Path

from depositarai.operations.models.preparation import (
    fetch,
    import_embedding,
    prepare,
    verify,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("fetch", "copy", "verify"))
    parser.add_argument(
        "--source",
        type=Path,
        help="model folder for copy or local GGUF for fetch",
    )
    parser.add_argument(
        "--destination",
        required=True,
        type=Path,
        help="folder to stage, copy to or verify",
    )
    parser.add_argument(
        "--model-set",
        choices=("api", "embedding", "embedding-r07"),
        help="embedding-r07 is our own training and needs its own index",
    )
    args = parser.parse_args()
    if args.model_set is not None and args.action != "fetch":
        parser.error("--model-set is only for fetch")
    if args.action == "copy":
        if args.source is None:
            parser.error("copy requires --source")
        receipt = prepare(args.source, args.destination)
    elif args.action == "fetch":
        embed = args.model_set in {"embedding", "embedding-r07"}
        if embed and args.source is None:
            parser.error("--model-set embedding requires --source LOCAL_GGUF")
        try:
            receipt = (
                import_embedding(
                    args.source,
                    args.destination,
                    r07=args.model_set == "embedding-r07",
                )
                if embed
                else fetch(args.destination, source=args.source)
            )
        except (OSError, ValueError) as error:
            parser.exit(1, f"fetch failed: {error}\n")
    else:
        receipt = verify(args.destination)
    print(
        json.dumps(
            {
                "models": receipt["models"],
                "files": len(receipt["files"]),
                "bytes": sum(v["bytes"] for v in receipt["files"].values()),
            }
        )
    )
