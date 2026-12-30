"""Manage shared searches without printing queries or results."""

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from depositarai import private_io
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.errors import BundleError
from depositarai.quality.capture import (
    capture_run,
    expected_manifest,
    load_cases,
)
from depositarai.quality.evaluator import evaluate
from depositarai.serialization import strict_json

from . import files, replay
from .limits import TraceLimits
from .quality import capture
from .store import TraceStore


def _limits(path: Path | None):
    if path is None:
        return TraceLimits()
    with private_io.opened_directory(path.parent) as fd:
        value = strict_json(
            private_io.read_file(fd, path.name, mode=0o600, max_bytes=65536)
        )
        if type(value) is not dict:
            raise ValueError("trace_limits_invalid")
        return TraceLimits(**value)


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    # Remove after 2027-03-31: older scripts use --session.
    identifier = ("--shared-search-id", "--session")
    # Prune shared searches at their recorded expiry, normally seven days.
    for name in ("inspect", "export", "delete", "prune", "quality"):
        command = commands.add_parser(name)
        command.add_argument(
            "--root",
            type=Path,
            required=True,
            help="private folder of shared searches",
        )
        command.add_argument(
            "--limits", type=Path, help="JSON file of storage limits"
        )
        if name not in {"inspect", "prune"}:
            command.add_argument(
                *identifier, required=True, help="ID of the shared search"
            )
        elif name == "inspect":
            command.add_argument(*identifier, help="ID of the shared search")
        if name in {"export", "quality"}:
            command.add_argument(
                "--output",
                type=Path,
                required=True,
                help="new folder for the output",
            )
        if name == "quality":
            command.add_argument(
                "--plan",
                type=Path,
                required=True,
                help="JSON file of quality test cases",
            )
            command.add_argument(
                "--case", required=True, help="case ID in the test plan"
            )
            command.add_argument(
                "--bundle",
                type=Path,
                required=True,
                help="catalog bundle for this search",
            )
            command.add_argument(
                "--expected-manifest-sha256",
                help="SHA-256 of the bundle manifest",
            )
            command.add_argument("--manifest", help=argparse.SUPPRESS)
    diagnostic = commands.add_parser("replay")
    source = diagnostic.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--root", type=Path, help="private folder of shared searches"
    )
    source.add_argument(
        "--export", type=Path, help="folder of an exported shared search"
    )
    diagnostic.add_argument(
        "--limits", type=Path, help="JSON file of storage limits"
    )
    diagnostic.add_argument(*identifier, help="ID of the shared search")
    return parser


def _export(args: argparse.Namespace, store: TraceStore):
    value = store.export(args.shared_search_id)
    events = value.pop("events")
    value["event_files"] = [
        files.event_name(event["turn"]) for event in events
    ]
    with capture_run(args.output, excluded=[args.root]) as output:
        output.write_json(
            files.MANIFEST, value, max_bytes=files.MANIFEST_BYTES
        )
        for event, name in zip(events, value["event_files"]):
            output.write_json(name, event)
    return {
        "status": "exported",
        "complete": value["complete"],
        "expires_at": value["manifest"]["expires_at"],
    }


def _quality(args: argparse.Namespace, store: TraceStore):
    plan = load_cases(args.plan)
    bundle = CatalogBundle.load(
        args.bundle,
        expected_manifest_sha256=args.expected_manifest_sha256,
        retain_display=True,
    )
    exported = store.export(args.shared_search_id)
    value = capture(exported, plan, args.case, bundle)
    report = evaluate(value, plan, bundle=bundle)
    with capture_run(
        args.output, excluded=[args.root, args.plan, args.bundle]
    ) as output:
        output.write_json("capture.json", value)
        output.write_json("report.json", report)
    return {
        "status": "quality_exported",
        "expires_at": exported["manifest"]["expires_at"],
        "quality": report["status"],
        "unmeasured_turn_count": report["summary"]["unmeasured_turn_count"],
    }


def _replay(args: argparse.Namespace):
    limits = _limits(args.limits)
    if args.export is not None and args.shared_search_id is None:
        return replay.render(replay.read_export(args.export, limits))
    if args.root is not None and args.shared_search_id is not None:
        return replay.render(
            TraceStore(args.root, limits).export(args.shared_search_id)
        )
    raise ValueError("trace_replay_source_invalid")


def _execute(args: argparse.Namespace):
    if args.command == "replay":
        return _replay(args)
    store = TraceStore(args.root, _limits(args.limits))
    if args.command == "inspect":
        return {
            "status": "inspected",
            "sessions": store.inspect(args.shared_search_id),
        }
    if args.command == "delete":
        removed = store.delete(args.shared_search_id)
        status = "deleted" if removed else "not_found"
        return {"status": status, "removed": removed}
    if args.command == "prune":
        return {"status": "pruned", "removed": store.prune()}
    if args.command == "export":
        return _export(args, store)
    return _quality(args, store)


def main(argv: Sequence[str] | None = None):
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command == "quality":
        args.expected_manifest_sha256 = expected_manifest(parser, args)
        if args.expected_manifest_sha256 is None:
            parser.error("quality requires --expected-manifest-sha256")
    try:
        result = _execute(args)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        RecursionError,
        BundleError,
    ):
        print(
            json.dumps(
                {"status": "unavailable", "error": "trace_operation_failed"}
            )
        )
        return 2
    if isinstance(result, str):
        print(result)
        return 0
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return int(
        result["status"] == "not_found" or result.get("quality") == "failed"
    )
