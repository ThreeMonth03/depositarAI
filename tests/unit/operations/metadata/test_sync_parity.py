"""Replay synthetic HTTP and compare the complete sync transcript."""

import json
import unittest
from collections import deque
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

import pytest

from search.catalog.build import identity
from search.operations import cli
from search.operations.metadata import source, sync
from tests.unit.operations.metadata.test_source import Response, dataset, wire

pytestmark = pytest.mark.unit

FIXTURE = Path(__file__).with_name("sync_parity.json")
FIXTURE_BUILDER_SHA256 = (
    "dfac84f3e7c3a3ecbbded67dc1a577bc6c375b60b21919b06b48f39e09eb09b7"
)


class ReplayConnection(source._PageConnection):
    def __init__(self, url, deadline, replay):
        super().__init__(url, deadline)
        self.url = url.geturl()
        self.replay = replay

    def send(self, data):
        now = self.replay.monotonic()
        self.replay.events.append(
            ["request", now, self.deadline, self.url, data.decode("ascii")]
        )

    def getresponse(self):
        outcome = self.replay.responses.popleft()
        self.replay.now += 0.125
        if outcome == "timeout":
            raise TimeoutError("synthetic response timeout")
        if outcome in {"403", "404", "503"}:
            return Response(b"", [], status=int(outcome))
        count, results = {
            "page": (1, [dataset()]),
            "changed_page": (1, [dataset(notes="changed between scans")]),
            "two_records_count_3": (3, [dataset(), dataset(2)]),
            "one_record_count_7": (7, [dataset()]),
            "end": (0, []),
        }[outcome]
        return Response(wire({"count": count, "results": results}), [])


class Replay:
    def __init__(self, responses):
        self.responses = deque(responses)
        self.events = []
        self.now = 0.0

    def monotonic(self):
        return self.now

    def time(self):
        return 1_700_000_000 + self.now

    def sleep(self, seconds):
        self.events.append(["sleep", self.now, seconds])
        self.now += seconds

    def uniform(self, lower, upper):
        self.events.append(["jitter", self.now, lower, upper])
        return (lower + upper) / 2

    def connect(self, url, deadline):
        return ReplayConnection(url, deadline, self)


def replay_sync(responses, outer_deadline):
    replay = Replay(responses)
    stdout, stderr = StringIO(), StringIO()
    with TemporaryDirectory(prefix="depositar-metadata-parity-") as temporary:
        cache = Path(temporary)
        cli_args = ["--config", str(cache / "unused-product.json"), "sync"]
        # Use the retry-enabled sync from staging and the CLI's real output
        # and exit handling.
        with (
            # Keep the recorded bundle and receipt IDs stable across
            # source edits. The catalog tests verify the real source closure.
            patch.object(
                identity, "source_digest", return_value=FIXTURE_BUILDER_SHA256
            ),
            patch.object(source, "_PageConnection", replay.connect),
            patch.object(
                source.socket,
                "getaddrinfo",
                side_effect=AssertionError("unexpected DNS lookup"),
            ),
            patch.object(
                source.socket,
                "socket",
                side_effect=AssertionError("unexpected socket creation"),
            ),
            patch.object(source, "time", replay),
            patch.object(sync, "time", replay),
            patch.object(sync, "random", replay),
            patch.object(
                sync, "uuid", SimpleNamespace(uuid4=lambda: UUID(int=1))
            ),
            patch.object(
                cli,
                "_command_report",
                side_effect=lambda _options: sync.sync(
                    cache, retry_source=True, outer_deadline=outer_deadline
                ),
            ),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            exit_status = cli.main(cli_args)
        records = [
            *cache.glob("*.json"),
            *cache.glob("runs/*/*.json"),
        ]
        receipts = {
            str(path.relative_to(cache)): path.read_text().replace(
                temporary, "<cache>"
            )
            for path in records
        }
    if replay.responses:
        raise AssertionError(
            f"unused HTTP fixture responses: {replay.responses}"
        )
    return {
        "events": replay.events,
        "exit_status": exit_status,
        "stdout": stdout.getvalue().replace(temporary, "<cache>"),
        "stderr": stderr.getvalue().replace(temporary, "<cache>"),
        "receipts": receipts,
    }


class MetadataSyncParityTests(unittest.TestCase):
    def test_sync_matches_the_recorded_transcript(self):
        fixture = json.loads(FIXTURE.read_text())["cases"]
        self.assertTrue(fixture)
        for name, case in fixture.items():
            with self.subTest(name=name):
                self.assertEqual(
                    case["expected"],
                    replay_sync(case["responses"], case["outer_deadline"]),
                )
