"""Aggregate private batch captures against one complete quality plan,
offline.
"""

import argparse
import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any, NoReturn, Protocol, cast

from search.operations.shared import private_io
from search.quality import batches
from search.serialization import strict_json

MAX_PLAN_BYTES = 64 * 1024


class _PrivateBatchFiles(Protocol):
    """The file operations this CLI uses from the frozen catalog helper."""

    def open_directory(self, path: Path, /) -> int: ...

    def read_file(
        self, parent_fd: int, name: str, *, mode: int, max_bytes: int
    ) -> bytes: ...

    def verify_directory(self, parent_fd: int, path: Path, /) -> None: ...

    def write_json(
        self,
        parent_fd: int,
        name: str,
        value: dict[str, Any],
        *,
        max_bytes: int,
    ) -> None: ...


batch_files = cast(_PrivateBatchFiles, private_io)


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        del message
        raise ValueError("quality_batches_arguments_invalid")


def _read(path: Path, maximum: int) -> bytes:
    path = Path(path)
    directory = batch_files.open_directory(path.parent)
    try:
        raw = batch_files.read_file(
            directory, path.name, mode=0o600, max_bytes=maximum
        )
        batch_files.verify_directory(directory, path.parent)
        return raw
    finally:
        os.close(directory)


def _files(path: Path) -> dict[str, bytes]:
    directory = batch_files.open_directory(path)
    try:
        result = {
            name: batch_files.read_file(
                directory,
                name,
                mode=0o600,
                max_bytes=batches.MAX_RECEIPT_BYTES
                if name == "run.json"
                else batches.MAX_FILE_BYTES,
            )
            for name in sorted(batches.NAMES)
        }
        batch_files.verify_directory(directory, path)
        return result
    finally:
        os.close(directory)


def _write(path: Path, report: dict[str, Any]) -> None:
    path = Path(path)
    directory = batch_files.open_directory(path.parent)
    try:
        batch_files.verify_directory(directory, path.parent)
        batch_files.write_json(
            directory, path.name, report, max_bytes=batches.MAX_TOTAL_BYTES
        )
        batch_files.verify_directory(directory, path.parent)
    finally:
        os.close(directory)


def main(argv: Sequence[str] | None = None) -> int:
    parser = _Parser(description=__doc__)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument(
        "--batch",
        action="append",
        nargs=2,
        type=Path,
        metavar=("SUBPLAN", "CAPTURE_DIRECTORY"),
        default=[],
    )
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    try:
        args = parser.parse_args(argv)
        batch_paths: list[list[Path]] = args.batch
        if len(batch_paths) > 32:
            raise ValueError("batch count invalid")
        full_plan = cast(object, strict_json(_read(args.plan, MAX_PLAN_BYTES)))
        baseline = (
            cast(
                object,
                strict_json(_read(args.baseline, batches.MAX_RECEIPT_BYTES)),
            )
            if args.baseline
            else None
        )
        records: list[dict[str, Any]] = []
        total = 0
        for plan, directory in batch_paths:
            files = _files(directory)
            total += sum(len(raw) for raw in files.values())
            if total > batches.MAX_TOTAL_BYTES:
                raise ValueError("input too large")
            records.append(
                {
                    "plan": strict_json(_read(plan, MAX_PLAN_BYTES)),
                    "files": files,
                }
            )
        report: dict[str, Any] = batches.aggregate(
            full_plan, records, baseline=baseline
        )
        _write(args.output, report)
        summary: dict[str, Any] = {
            "status": report["status"],
            "plan_sha256": report["plan_sha256"],
            "summary": report["summary"],
            "batch_count": len(records),
            "topical_relevance": report["topical_relevance"],
        }
        if "relevance_summary" in report:
            summary["relevance_summary"] = report["relevance_summary"]
        code = 0 if report["status"] == "passed" else 1
    except (
        OSError,
        ValueError,
        TypeError,
        OverflowError,
        RuntimeError,
        RecursionError,
    ):
        summary, code = (
            {
                "status": "invalid_input",
                "error": "quality_batches_input_invalid",
            },
            2,
        )
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return code
