"""Staged image sources retire only when no product record names them."""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from search.operations import cli, lifecycle
from search.operations.config import GPUConfig, ProductConfig
from search.operations.deployment import source_bundle, teardown
from search.operations.deployment.images import authority as image_authority
from search.operations.deployment.images import retention
from search.operations.deployment.images import staging as image_staging
from search.operations.shared import private_io
from search.operations.state import locked_state
from tests.unit.deployment.images.fixtures import (
    ImageStagingFixture,
    fixture_tree,
)


ROOT = Path(__file__).resolve().parents[4]
RECORDS = ("stage-started", "stage-complete", "image-complete")
WHOLE = ("source",) + RECORDS
RELEASE = "release-" + "1" * 12 + "-" + "2" * 12
OTHER_RELEASE = "release-" + "1" * 12 + "-" + "3" * 12
INFERENCE = "inference-" + "4" * 12
OLD, NEW, GONE, SPARE = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)


class State:
    """Write private, canonical state records as their owners do."""

    def __init__(self, config):
        self.root = config.state_root

    def directory(self, relative):
        path = self.root
        for part in Path(relative).parts:
            path = path / part
            if not path.exists():
                path.mkdir(mode=0o700)
                path.chmod(0o700)
        return path

    def write(self, relative, value):
        path = self.root / relative
        self.directory(path.parent.relative_to(self.root))
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(private_io.canonical(value))
        path.chmod(0o600)

    def stage(self, revision, parts=WHOLE):
        """One staged source: its directory and the given receipts."""
        name = "image-builds/source-" + revision
        for part in parts:
            if part == "source":
                self.write(name + "/manifest.json", {"revision": revision})
            else:
                self.write(
                    f"{name}.{part}.json", {"revision": revision, "at": part}
                )

    def staged(self):
        parent = self.root / "image-builds"
        return sorted(os.listdir(parent)) if parent.exists() else []

    def tree(self):
        return {
            str(path.relative_to(self.root)): (
                path.read_bytes() if path.is_file() else path.is_symlink()
            )
            for path in sorted(self.root.rglob("*"))
        }


def entries(revision, parts=WHOLE):
    return sorted(
        "source-" + revision
        if part == "source"
        else f"source-{revision}.{part}.json"
        for part in parts
    )


def product_config(root):
    config = ProductConfig(
        2,
        root / "product",
        root / "api-models",
        root / "embedding-models",
        root / "reranker-models",
        GPUConfig("GPU-a", ("GPU-b", "GPU-c"), "GPU-d"),
    )
    with locked_state(config, create=True):
        pass
    return config


# Each record a reader takes its revision from, written as its owner does.
REFERENCES = (
    ("image-candidate.json", {"image-candidate.json": {}}),
    ("active.json", {"active.json": {}}),
    ("release-candidate.json", {"release-candidate.json": {}}),
    ("inference-candidate.json", {"inference-candidate.json": {}}),
    ("releases/" + RELEASE, {f"releases/{RELEASE}/started.json": {}}),
    (
        "releases/" + RELEASE,
        {
            f"releases/{RELEASE}/started.json": {},
            f"releases/{RELEASE}/compose.json": {"name": "x"},
            f"releases/{RELEASE}/complete.json": {},
        },
    ),
    ("inference/" + INFERENCE, {f"inference/{INFERENCE}/started.json": {}}),
    ("gateway", {"gateway/intent.json": {}, "gateway/prepared.json": {}}),
    (
        "gateway-standby",
        {
            "gateway-standby/intent.json": {},
            "gateway-standby/previous.json": {"previous": True},
        },
    ),
)


class RetireImagesTests(unittest.TestCase):
    def setUp(self):
        self.config, self.state = self.fresh()

    def fresh(self):
        temporary = tempfile.TemporaryDirectory(prefix="depositar-retire-")
        self.addCleanup(temporary.cleanup)
        config = product_config(Path(temporary.name))
        return config, State(config)

    def refer(self, state, records, revision):
        for relative, value in records.items():
            if relative.endswith("compose.json") or "previous" in relative:
                state.write(relative, value)
            else:
                state.write(relative, {"revision": revision, **value})

    def refused(self, config, state, code):
        before = state.tree()
        with self.assertRaises(retention.RetentionError) as raised:
            lifecycle.retire_images(config)
        self.assertEqual((code,), raised.exception.args)
        self.assertEqual(before, state.tree())

    def test_unreferenced_sources_move_with_every_receipt(self):
        self.state.stage(OLD)
        self.state.stage(NEW)
        self.state.stage(GONE, ("source", "stage-started", "stage-complete"))
        receipt = self.state.root / "image-builds" / entries(OLD)[1]
        before = receipt.read_bytes()

        result = lifecycle.retire_images(self.config)

        self.assertEqual(
            {
                "schema_version": 1,
                "status": "images_retired",
                "active_changed": False,
                "retired": "retired-images/0001",
                "resumed": None,
                "sources": [OLD, NEW, GONE],
                "kept": {},
                "staged": 0,
                "limit": image_staging.MAX_SOURCE_SLOTS,
            },
            result,
        )
        self.assertEqual([], self.state.staged())
        # retired/ is left to the teardown commands of every checkout.
        self.assertFalse((self.state.root / "retired").exists())
        entry = self.state.root / "retired-images/0001"
        self.assertEqual(
            sorted(
                entries(OLD)
                + entries(NEW)
                + entries(GONE, ("source", "stage-started", "stage-complete"))
                + ["retired.json"]
            ),
            sorted(os.listdir(entry)),
        )
        self.assertEqual(before, (entry / receipt.name).read_bytes())
        self.assertEqual(
            {"revision": OLD},
            json.loads(
                (entry / ("source-" + OLD) / "manifest.json").read_text()
            ),
        )
        self.assertEqual(
            {
                "schema_version": 1,
                "kind": "images",
                "sources": {
                    OLD: "images_staged",
                    NEW: "images_staged",
                    GONE: "source_staged",
                },
                "kept": {},
            },
            json.loads((entry / "retired.json").read_text()),
        )

    def test_each_record_keeps_the_source_it_names(self):
        for label, records in REFERENCES:
            with self.subTest(label=label, records=sorted(records)):
                config, state = self.fresh()
                state.stage(OLD)
                state.stage(GONE)
                self.refer(state, records, OLD)

                result = lifecycle.retire_images(config)

                self.assertEqual({OLD: [label]}, result["kept"])
                self.assertEqual([GONE], result["sources"])
                self.assertEqual(1, result["staged"])
                self.assertEqual(entries(OLD), state.staged())

    def test_application_only_upgrade_keeps_both_running_builds(self):
        """A release runs NEW's images beside an inference built at OLD."""
        self.state.stage(OLD)
        self.state.stage(NEW)
        self.state.stage(GONE)
        self.refer(
            self.state,
            {
                "image-candidate.json": {},
                "active.json": {},
                f"releases/{RELEASE}/started.json": {},
                f"releases/{RELEASE}/complete.json": {},
            },
            NEW,
        )
        self.refer(
            self.state,
            {
                f"inference/{INFERENCE}/started.json": {"schema_version": 2},
                f"inference/{INFERENCE}/complete.json": {},
                "inference-candidate.json": {},
            },
            OLD,
        )

        result = lifecycle.retire_images(self.config)

        self.assertEqual([GONE], result["sources"])
        self.assertEqual(
            {
                OLD: ["inference-candidate.json", "inference/" + INFERENCE],
                NEW: [
                    "active.json",
                    "image-candidate.json",
                    "releases/" + RELEASE,
                ],
            },
            result["kept"],
        )
        self.assertEqual(entries(OLD) + entries(NEW), self.state.staged())

    def test_rollback_window_keeps_the_previous_build_until_it_ends(self):
        for revision in (OLD, NEW, GONE):
            self.state.stage(revision)
        self.refer(
            self.state,
            {
                "image-candidate.json": {},
                "active.json": {},
                "gateway/intent.json": {},
                f"releases/{OTHER_RELEASE}/started.json": {},
            },
            NEW,
        )
        self.refer(
            self.state,
            {
                "gateway-standby/intent.json": {},
                "gateway-standby/previous.json": {"previous": True},
                f"releases/{RELEASE}/started.json": {},
            },
            OLD,
        )

        first = lifecycle.retire_images(self.config)

        self.assertEqual([GONE], first["sources"])
        self.assertEqual(
            ["gateway-standby", "releases/" + RELEASE], first["kept"][OLD]
        )
        # stop-release --end-rollback retires the slot and its binding.
        moved = self.state.directory("retired/0002-release")
        for name in ("gateway-standby", "releases/" + RELEASE):
            os.rename(self.state.root / name, moved / Path(name).name)
        self.state.write("retired/0002-release/retired.json", {})

        second = lifecycle.retire_images(self.config)

        self.assertEqual("retired-images/0002", second["retired"])
        # Teardown, including an older checkout's, still allocates retired/.
        self.assertEqual(
            ["0002-release"], os.listdir(self.state.root / "retired")
        )
        with locked_state(self.config) as store:
            parent, index = teardown._open_retired(store)
            os.close(parent)
        self.assertEqual(3, index)
        self.assertEqual([OLD], second["sources"])
        self.assertEqual([NEW], list(second["kept"]))
        self.assertEqual(entries(NEW), self.state.staged())

    def test_second_run_changes_nothing(self):
        self.state.stage(OLD)
        self.state.stage(GONE)
        self.refer(self.state, {"image-candidate.json": {}}, OLD)
        lifecycle.retire_images(self.config)
        before = self.state.tree()

        result = lifecycle.retire_images(self.config)

        self.assertIsNone(result["retired"])
        self.assertIsNone(result["resumed"])
        self.assertEqual([], result["sources"])
        self.assertEqual({OLD: ["image-candidate.json"]}, result["kept"])
        self.assertEqual(before, self.state.tree())

    def test_without_staged_sources_nothing_is_created(self):
        result = lifecycle.retire_images(self.config)
        self.assertIsNone(result["retired"])
        self.assertFalse((self.state.root / "retired-images").exists())

    def test_ambiguous_sources_and_operations_move_nothing(self):
        def unknown(state):
            state.write("image-builds/notes.json", {})

        def symlink(state):
            state.directory("image-builds")
            (state.root / "image-builds" / ("source-" + SPARE)).symlink_to(
                state.root
            )

        def partial(state):
            state.stage(SPARE, ("source", "stage-started"))

        def started(state):
            state.write(
                "op-" + "1" * 32 + ".json",
                {
                    "schema_version": 1,
                    "operation": "build-images",
                    "source_revision": SPARE,
                    "status": "started",
                    "active_changed": False,
                },
            )

        def switch(state):
            state.write("gateway-switch/intent.json", {"revision": SPARE})

        for code, change in (
            ("image_retention_unknown_state", unknown),
            ("image_retention_unknown_state", symlink),
            ("image_retention_partial_source", partial),
            ("image_retention_operation_incomplete", started),
            ("image_retention_switch_open", switch),
        ):
            with self.subTest(change=change.__name__):
                config, state = self.fresh()
                state.stage(GONE)
                change(state)
                self.refused(config, state, code)

    def test_unreadable_references_move_nothing(self):
        def invalid(relative, value):
            def change(state):
                state.write(relative, value)

            change.__name__ = relative
            return change

        def noncanonical(state):
            path = state.root / "active.json"
            path.write_bytes(b'{ "revision": "' + OLD.encode() + b'" }')
            path.chmod(0o600)

        for change in (
            invalid("active.json", {"revision": "a" * 12}),
            invalid("image-candidate.json", ["not", "a", "record"]),
            invalid(f"releases/{RELEASE}/compose.json", {"name": "x"}),
            invalid("releases/release-unknown/started.json", {}),
            invalid(f"inference/{INFERENCE}/started.json", {"schema": 2}),
            invalid("gateway-standby/prepared.json", {"revision": OLD}),
            noncanonical,
        ):
            with self.subTest(change=change.__name__):
                config, state = self.fresh()
                state.stage(GONE)
                change(state)
                self.refused(
                    config, state, "image_retention_reference_invalid"
                )

    def test_unsafe_ancestor_refuses_retirement(self):
        self.state.stage(GONE)
        self.state.root.parent.chmod(0o777)
        self.refused(
            self.config, self.state, "image_retention_provider_managed"
        )

    def test_retained_binding_markers_refuse_retirement(self):
        self.state.stage(GONE)
        for name in ("binding-owner.json", "binding-reservation.json"):
            with self.subTest(name=name):
                path = self.state.root / name
                path.touch()
                before = self.state.tree()
                with self.assertRaises(ValueError) as raised:
                    lifecycle.retire_images(self.config)
                failure = cli._failure_report(
                    raised.exception, "retire-images"
                )
                self.assertEqual(
                    failure["error_code"], "legacy_dual_host_state"
                )
                self.assertEqual(failure["legacy_state_file"], name)
                self.assertEqual(before, self.state.tree())
                path.unlink()

    def test_interrupted_retirement_is_finished_before_new_work(self):
        self.state.stage(OLD)
        self.state.stage(NEW)
        real, calls = os.rename, []

        def interrupted(*arguments, **options):
            calls.append(arguments)
            if len(calls) == 2:
                raise OSError("interrupted")
            return real(*arguments, **options)

        with (
            mock.patch.object(os, "rename", side_effect=interrupted),
            self.assertRaises(retention.RetentionError) as raised,
        ):
            lifecycle.retire_images(self.config)
        self.assertEqual(("image_retention_failed",), raised.exception.args)
        entry = self.state.root / "retired-images/0001"
        # The intent left first, so build-images sees a partial source.
        self.assertEqual(entries(OLD, ["stage-started"]), os.listdir(entry))
        self.assertNotIn(
            entries(OLD, ["stage-started"])[0], self.state.staged()
        )
        self.state.stage(GONE)

        result = lifecycle.retire_images(self.config)

        self.assertEqual("retired-images/0001", result["resumed"])
        self.assertEqual("retired-images/0002", result["retired"])
        self.assertEqual([NEW, GONE], result["sources"])
        self.assertEqual([], self.state.staged())
        self.assertEqual(
            sorted(entries(OLD) + ["retired.json"]), sorted(os.listdir(entry))
        )
        self.assertEqual(
            {OLD: "images_staged"},
            json.loads((entry / "retired.json").read_text())["sources"],
        )
        self.assertIsNone(lifecycle.retire_images(self.config)["resumed"])

    def test_inconsistent_interrupted_entries_move_nothing(self):
        def two_open(state):
            state.directory("retired-images/0001")
            state.directory("retired-images/0002")

        def overlapping(state):
            state.write(
                "retired-images/0001/" + entries(SPARE, ["stage-started"])[0],
                {},
            )
            state.stage(SPARE)

        def now_named(state):
            state.write(
                "retired-images/0001/" + entries(SPARE, ["stage-started"])[0],
                {},
            )
            state.stage(SPARE, ("source", "stage-complete", "image-complete"))
            state.write("image-candidate.json", {"revision": SPARE})

        def foreign(state):
            state.write("retired-images/0001/notes.json", {})

        def unknown_entry(state):
            state.directory("retired-images/notes")

        for change in (
            two_open,
            overlapping,
            now_named,
            foreign,
            unknown_entry,
        ):
            with self.subTest(change=change.__name__):
                config, state = self.fresh()
                state.stage(GONE)
                change(state)
                self.refused(
                    config, state, "image_retention_retired_state_invalid"
                )

    def test_status_counts_staged_sources_against_the_limit(self):
        self.assertEqual(
            {"staged": 0, "limit": image_staging.MAX_SOURCE_SLOTS},
            lifecycle.status(self.config)["image_sources"],
        )
        self.state.stage(OLD)
        self.state.stage(NEW, ("source", "stage-started"))
        self.assertEqual(
            2, lifecycle.status(self.config)["image_sources"]["staged"]
        )


class RealReaderTests(unittest.TestCase):
    """The records that keep a source are the ones real readers use."""

    def setUp(self):
        self.fixture = ImageStagingFixture(self)
        self.fixture.invoke()
        self.config = self.fixture.config
        self.state = State(self.config)
        self.revision = self.fixture.revision
        self.own = self.fixture.read("image-complete")
        for revision in (OLD, GONE):
            self.state.stage(revision)

    def move_candidate(self):
        """Make another build the latest, as a later build-images does."""
        self.state.stage(NEW)
        with locked_state(self.config) as store:
            store.write(
                "image-candidate.json",
                {**self.own, "revision": NEW},
                replace=True,
            )

    def current_plan(self):
        """An application-only change of the fixture source."""
        sources = dict(self.fixture.sources)
        sources["web/src/main.tsx"] += b"\n# newer application\n"
        tree = fixture_tree(sources)
        tree["search/catalog/query.py"]["mode"] = "100755"
        return source_bundle.plan_source_bundle("f" * 40, tree, sources)

    def retire(self, kept):
        result = lifecycle.retire_images(self.config)
        self.assertEqual(kept, result["kept"])
        return result

    def test_latest_build_is_read_after_retirement(self):
        result = self.retire({self.revision: ["image-candidate.json"]})
        self.assertEqual([OLD, GONE], result["sources"])
        with locked_state(self.config) as store:
            self.assertEqual(
                self.own,
                image_authority.read_completed_images(
                    self.config, store, self.fixture.plan
                ),
            )

    def test_previous_release_build_is_read_for_a_switch_back(self):
        self.move_candidate()
        self.state.write(
            f"releases/{RELEASE}/started.json", {"revision": self.revision}
        )
        self.state.write(
            "gateway-standby/intent.json", {"revision": self.revision}
        )
        self.state.write("gateway-standby/previous.json", {})
        self.retire(
            {
                self.revision: ["gateway-standby", "releases/" + RELEASE],
                NEW: ["image-candidate.json"],
            }
        )
        with locked_state(self.config) as store:
            self.assertEqual(
                self.own,
                image_authority.read_completed_images(
                    self.config, store, self.fixture.plan, own=True
                ),
            )

    def test_inference_origin_is_read_by_a_newer_application(self):
        self.move_candidate()
        self.state.write(
            f"inference/{INFERENCE}/started.json",
            {"schema_version": 2, "revision": self.revision},
        )
        self.retire(
            {
                self.revision: ["inference/" + INFERENCE],
                NEW: ["image-candidate.json"],
            }
        )
        with locked_state(self.config) as store:
            _origin, authority = (
                image_authority.read_completed_images_at_revision(
                    self.config, store, self.current_plan(), self.revision
                )
            )
        self.assertEqual(self.own, authority)

    def test_routed_release_build_is_read_beside_a_new_release(self):
        self.move_candidate()
        self.state.write("active.json", {"revision": self.revision})
        self.retire(
            {self.revision: ["active.json"], NEW: ["image-candidate.json"]}
        )
        with locked_state(self.config) as store:
            _origin, authority = (
                image_authority.read_completed_images_at_revision(
                    self.config, store, self.current_plan(), self.revision
                )
            )
        self.assertEqual(self.own, authority)

    def test_unnamed_build_leaves_its_readers(self):
        """Control: without a record the build retires and reads fail."""
        self.move_candidate()
        result = self.retire({NEW: ["image-candidate.json"]})
        self.assertIn(self.revision, result["sources"])
        with locked_state(self.config) as store:
            with self.assertRaises(OSError):
                image_authority.read_completed_images(
                    self.config, store, self.fixture.plan, own=True
                )


class RetentionLimitTests(unittest.TestCase):
    def test_full_budget_blocks_a_new_build_until_retirement(self):
        fixture = ImageStagingFixture(self)
        config = product_config(fixture.root)
        state = State(config)
        for number in range(image_staging.MAX_SOURCE_SLOTS):
            state.stage(f"{number:040x}")
        with self.assertRaises(image_staging.ImageStagingError) as raised:
            fixture.invoke()
        self.assertEqual(
            ("image_staging_retention_limit",), raised.exception.args
        )

        result = lifecycle.retire_images(config)

        self.assertEqual(
            image_staging.MAX_SOURCE_SLOTS, len(result["sources"])
        )
        self.assertEqual(fixture.revision, fixture.invoke()["revision"])
        self.assertEqual(
            {"staged": 1, "limit": image_staging.MAX_SOURCE_SLOTS},
            lifecycle.status(config)["image_sources"],
        )


class ReaderInventoryTests(unittest.TestCase):
    """Every reader of staged evidence takes a revision retention keeps.

    A new reader fails this test until the retention rule is reviewed.
    """

    # (module, reader, passes own=) -> the record naming the revision read.
    READERS = {
        ("inference.py", "read_completed_images", False): "candidate",
        ("inference.py", "read_completed_images_at_revision", False): (
            "inference slot started.json"
        ),
        ("release/controller.py", "read_completed_images", False): (
            "candidate"
        ),
        ("release/peer.py", "read_completed_images_at_revision", False): (
            "active.json"
        ),
        ("gateway/preparation.py", "read_completed_images", False): (
            "candidate"
        ),
        ("gateway/preparation.py", "read_completed_images", True): (
            "release slot and gateway-standby binding"
        ),
        # Activation reads the candidate; a switch back reads the build
        # of the standby binding's revision, as the binding names it.
        ("gateway/activation.py", "read_completed_images", True): (
            "candidate, or release slot and gateway-standby binding"
        ),
        ("payload/collect.py", "read_completed_images", False): "candidate",
        ("provider/adoption.py", "read_completed_images", False): (
            "candidate"
        ),
        ("provider/runtime.py", "read_completed_images", False): "candidate",
    }

    def test_every_reader_is_reviewed(self):
        found = set()
        for path in sorted((ROOT / "search").rglob("*.py")):
            name = str(path.relative_to(ROOT)).removeprefix(
                "search/operations/deployment/"
            )
            if name == "images/authority.py":
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr.startswith("read_completed_images")
                ):
                    own = any(item.arg == "own" for item in node.keywords)
                    found.add((name, node.func.attr, own))
        self.assertEqual(set(self.READERS), found)

    def test_only_image_owners_open_the_staging_directory(self):
        owners = {
            "search/operations/deployment/images/staging.py",
            "search/operations/deployment/images/authority.py",
            "search/operations/deployment/images/retention.py",
            # Name the directory only to classify state, never to read it.
            "search/operations/local_status.py",
            "search/operations/deployment/first_activation.py",
        }
        found = {
            str(path.relative_to(ROOT))
            for path in (ROOT / "search").rglob("*.py")
            if '"image-builds"' in path.read_text(encoding="utf-8")
        }
        self.assertEqual(owners, found)


if __name__ == "__main__":
    unittest.main()
