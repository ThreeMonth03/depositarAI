"""Compare catalog recipe and embedding input bytes with a base checkout."""

import argparse
import filecmp
import json
import subprocess
import sys
import tempfile
from pathlib import Path


def _write_inputs(root, bundle_path, manifest, output):
    sys.path.insert(0, str(root / "src"))
    from depositarai.catalog import embedding
    from depositarai.catalog.build.identity import SOURCE_FILES, source_digest
    from depositarai.catalog.bundle import CatalogBundle
    from depositarai.operations.catalog import backend, chunks
    from depositarai.serialization import canonical_json

    bundle = CatalogBundle.load(
        bundle_path, expected_manifest_sha256=manifest, verify_membership=False
    )
    count = 0
    with output.open("wb") as sink:
        for doc in bundle.documents:
            inputs = [
                embedding.document_text(doc["title"], chunk)
                for chunk in chunks.split(doc["content"])
            ]
            count += len(inputs)
            for start in range(0, len(inputs), embedding.MAX_EMBED_INPUTS):
                sink.write(
                    canonical_json(
                        embedding.request_payload(
                            inputs[start : start + embedding.MAX_EMBED_INPUTS],
                            truncate=True,
                        )
                    )
                )
    recipe = sorted(
        {
            *SOURCE_FILES,
            *backend.DATA_FILES,
            *backend.STAGED_FILES,
            *backend.BUILD_FILES,
        }
    )
    print(
        json.dumps(
            {
                "recipe": recipe,
                "builder": source_digest(),
                "datasets": len(bundle.documents),
                "inputs": count,
            }
        )
    )


def _capture(root, bundle, manifest, output):
    return json.loads(
        subprocess.check_output(
            [
                sys.executable,
                "-I",
                __file__,
                str(root),
                str(bundle),
                manifest,
                "--output",
                str(output),
            ]
        )
    )


def _compare(base, bundle, manifest):
    from depositarai.operations.shared.paths import repository_root

    root = repository_root()
    with tempfile.TemporaryDirectory() as directory:
        left, right = (Path(directory) / name for name in ("base", "head"))
        base_report = _capture(base, bundle, manifest, left)
        current = _capture(root, bundle, manifest, right)
        if base_report != current or any(
            (base / relative).read_bytes() != (root / relative).read_bytes()
            for relative in current["recipe"]
        ):
            raise SystemExit("catalog recipe differs")
        if not filecmp.cmp(left, right, shallow=False):
            raise SystemExit("catalog embedding inputs differ")
    print(
        "Recipe and vector input bytes identical"
        f" ({len(current['recipe'])} files, {current['datasets']} datasets,"
        f" {current['inputs']} inputs)"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "base", type=Path, help="checkout of the main baseline"
    )
    parser.add_argument("bundle", type=Path, help="verified sealed bundle")
    parser.add_argument("manifest", help="expected bundle manifest SHA-256")
    parser.add_argument("--output", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.output:
        _write_inputs(args.base, args.bundle, args.manifest, args.output)
    else:
        _compare(args.base.resolve(), args.bundle.resolve(), args.manifest)


if __name__ == "__main__":
    main()
