"""Prepare frozen profiles and a second catalog for offline derivation."""

import hashlib
import json
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from depositarai import private_io
from depositarai.catalog import policy
from depositarai.catalog.build import builder
from depositarai.operations.documents import (
    batches,
    controller,
    derivation,
    extractor,
    source,
)
from tests.support.ckan import dataset
from tests.support.document_storage import external_storage

IMAGE = {
    "image_id": "sha256:" + "a" * 64,
    "source_sha256": "b" * 64,
    "base_image": extractor.BASE_IMAGE,
}
REVISION = "f" * 40
DATASET = "00000000-0000-4000-8000-000000000001"


class DerivationFixture(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(external_storage(self.root))
        self.origin = self.root / "origin"
        self.target = self.root / "target"
        self.ids = [
            f"{index:08x}-1111-4111-8111-111111111111" for index in range(1, 4)
        ]
        self.csv = b"station,pH\nfixtureValue,7.2\n"
        self.pdf = b"%PDF-empty-fixture"
        self.rows = [
            dataset(
                id=DATASET,
                name="water",
                title="Original water",
                resources=[self.resource(i) for i in range(3)],
            )
        ]
        self.selection = self.root / "selection.json"
        self.selection.write_bytes(private_io.canonical(self.ids))
        self.selection.chmod(0o600)
        self.a = self.build("a")
        self.b = self.build("c")
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(
            patch.object(
                extractor,
                "source_identity",
                return_value=IMAGE["source_sha256"],
            )
        )
        self.aplan = self.prepare(self.a, self.origin)
        self.bplan = self.prepare(self.b, self.target)
        with (
            patch.object(source.time, "time", return_value=100),
            patch.object(source, "fetch", side_effect=self.fetch),
            patch.object(extractor, "build_image", return_value=IMAGE),
            patch.object(extractor, "extract", side_effect=self.parse),
        ):
            self.original_report = batches.run(
                self.a["bundle_path"], self.origin, self.aplan
            )

    def resource(self, index):
        format_ = "PDF" if index == 2 else "CSV"
        return {
            "id": self.ids[index],
            "name": "Water samples",
            "format": format_,
            "url": (
                "https://data.depositar.io/fixture/"
                + self.ids[index]
                + "."
                + format_.lower()
            ),
            "size": len(self.pdf if format_ == "PDF" else self.csv),
            "last_modified": "2026-10-01",
        }

    def build(self, source_hash, *, rows=None, builder_source=None):
        path = self.root / ("snapshot-" + source_hash + ".jsonl")
        path.write_bytes(
            b"".join(private_io.canonical(x) for x in (rows or self.rows))
        )
        path.chmod(0o600)
        output = self.root / "bundles"
        output.mkdir(mode=0o700, exist_ok=True)
        with patch.object(
            policy,
            "recipe_source_identity",
            return_value=builder_source or source_hash * 64,
        ):
            result = builder.build_bundle(path, output)
        return dict(result, snapshot_path=path)

    def prepare(self, bundle, state):
        return batches.prepare(
            bundle["bundle_path"],
            bundle["manifest_sha256"],
            state,
            self.selection,
        )["plan_sha256"]

    def fetch(self, resource):
        body = self.pdf if resource["format"] == "PDF" else self.csv
        mime = "application/pdf" if resource["format"] == "PDF" else "text/csv"
        return body, {
            "content_type": mime,
            "etag": None,
            "last_modified": None,
        }

    def parse(self, path, expected_format, *_args, **_kwargs):
        is_pdf = expected_format == "PDF"
        return {
            "schema_version": 1,
            "input_sha256": hashlib.sha256(
                Path(path).read_bytes()
            ).hexdigest(),
            "status": "empty_text" if is_pdf else "ok",
            "detected_mime": "application/pdf" if is_pdf else "text/csv",
            "columns": [] if is_pdf else ["station", "pH"],
            "text": "" if is_pdf else "station: fixtureValue; pH: 7.2",
            "text_truncated": False,
            "rows_observed": None if is_pdf else 1,
            "rows_complete": False,
            "may_require_ocr": is_pdf,
        }

    def terminal_profiles(self, *, selected=None):
        self.root = Path(tempfile.mkdtemp(prefix="terminal-", dir=self.root))
        self.ids = [
            f"{index:08x}-1111-4111-8111-111111111111" for index in range(1, 5)
        ]
        self.terminal_statuses = dict(
            zip(
                self.ids,
                ("ok", "empty_text", "unsupported_format", "parse_error"),
            )
        )
        bodies = dict(
            zip(
                self.ids,
                (
                    self.csv,
                    self.pdf,
                    b"unsupported fixture bytes",
                    b"%PDF-broken-fixture",
                ),
            )
        )
        resources = []
        for identifier, format_ in zip(self.ids, ("CSV", "PDF", "CSV", "PDF")):
            resources.append(
                {
                    "id": identifier,
                    "name": "Terminal result fixture",
                    "format": format_,
                    "url": "https://data.depositar.io/fixture/" + identifier,
                    "size": len(bodies[identifier]),
                    "last_modified": "2026-10-01",
                }
            )
        self.rows = [
            dict(self.rows[0], resources=resources[:2]),
            dict(
                self.rows[0],
                id="00000000-0000-4000-8000-000000000002",
                name="terminal-errors",
                resources=resources[2:],
            ),
        ]
        self.selection = self.root / "origin-selection.json"
        self.write(self.selection, self.ids)
        self.a = self.build("d")
        target_rows = deepcopy(self.rows)
        target_rows[0]["title"] = "Changed terminal metadata"
        self.b = self.build("e", rows=target_rows, builder_source="d" * 64)
        self.origin, self.target = self.root / "origin", self.root / "target"
        self.aplan = self.prepare(self.a, self.origin)
        statuses = {
            hashlib.sha256(body).hexdigest(): self.terminal_statuses[
                identifier
            ]
            for identifier, body in bodies.items()
        }

        def fetch(resource):
            body = bodies[resource["id"]]
            return body, {
                "content_type": "application/octet-stream",
                "etag": None,
                "last_modified": None,
            }

        def parse(path, expected_format, *_args, **_kwargs):
            report = self.parse(path, expected_format)
            status = statuses[report["input_sha256"]]
            if status in {"unsupported_format", "parse_error"}:
                report.update(
                    status=status,
                    detected_mime="application/octet-stream",
                    columns=[],
                    text="",
                    rows_observed=None,
                    may_require_ocr=False,
                )
            return report

        with (
            patch.object(source.time, "time", return_value=100),
            patch.object(source, "fetch", side_effect=fetch),
            patch.object(extractor, "build_image", return_value=IMAGE),
            patch.object(extractor, "extract", side_effect=parse),
        ):
            report = batches.run(
                self.a["bundle_path"], self.origin, self.aplan
            )
        self.assertEqual(
            (report["profile_count"], report["pending_count"]), (4, 0)
        )
        identifiers = [
            identifier
            for identifier, status in self.terminal_statuses.items()
            if selected is None or status in selected
        ]
        self.selection = self.root / "target-selection.json"
        self.write(self.selection, identifiers)
        self.bplan = self.prepare(self.b, self.target)
        return bodies

    def profile(self, root, identifier):
        outcome = json.loads(
            (root / "outcomes" / (identifier + ".json")).read_bytes()
        )
        return json.loads(
            (
                root / "profiles" / (outcome["profile_sha256"] + ".json")
            ).read_bytes()
        )

    @contextmanager
    def offline(self):
        with ExitStack() as stack:
            stack.enter_context(
                patch.object(
                    derivation, "require_clean_revision", return_value=REVISION
                )
            )
            for owner, name in (
                (source, "fetch"),
                (source, "acquire"),
                (extractor, "extract"),
                (extractor, "build_image"),
                (extractor, "helper_exists"),
                (extractor, "_call"),
            ):
                stack.enter_context(
                    patch.object(owner, name, side_effect=AssertionError(name))
                )
            yield

    def derive(self, **options):
        arguments = {
            "source_bundle": self.a["bundle_path"],
            "source_state_root": self.origin,
            "expected_source_plan_sha256": self.aplan,
            "bundle": self.b["bundle_path"],
            "state_root": self.target,
            "expected_plan_sha256": self.bplan,
        }
        arguments.update(options)
        with self.offline():
            return derivation.derive(**arguments)

    def assert_no_profiles(self):
        self.assertEqual([], list((self.target / "profiles").iterdir()))

    def assert_no_outcomes(self):
        self.assertEqual([], list((self.target / "outcomes").iterdir()))

    def assert_derivation_refused(self, code: str, **options):
        with self.assertRaisesRegex(derivation.DerivationError, code):
            self.derive(**options)

    def write(self, path, value):
        path.write_bytes(private_io.canonical(value))
        path.chmod(0o600)

    def replace_profile(self, identifier, profile):
        path = self.origin / "outcomes" / (identifier + ".json")
        outcome = json.loads(path.read_bytes())
        sha = controller.digest(profile)
        self.write(self.origin / "profiles" / (sha + ".json"), profile)
        outcome["profile_sha256"] = sha
        self.write(path, outcome)
