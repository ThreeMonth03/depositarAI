"""Check how derivation budgets and checkpoints limit each run."""

from unittest.mock import patch

from depositarai import private_io
from depositarai.operations.documents import (
    batches,
    controller,
    derivation,
    extractor,
    source,
)
from tests.support.derivation import IMAGE, DerivationFixture


class DerivationTests(DerivationFixture):
    def test_terminal_checkpoint_resume_preserves_error_and_lineage(self):
        self.terminal_profiles()
        first = self.derive(max_resources=3)
        self.assertEqual(
            (first["status"], first["profile_count"], first["pending_count"]),
            ("checkpoint", 3, 1),
        )
        proofs = self.snapshot(self.target / "derivations")
        second = self.derive(max_resources=1)
        self.assertEqual(
            (
                second["status"],
                second["derived_count"],
                second["failed_count"],
            ),
            ("partial", 1, 1),
        )
        self.assertEqual(second["pending_count"], 0)
        for path, raw in proofs.items():
            self.assertEqual(
                (self.target / "derivations" / path).read_bytes(), raw
            )
        done = self.snapshot(self.target)
        repeated = self.derive()
        self.assertEqual(
            (repeated["status"], repeated["derived_count"]), ("partial", 0)
        )
        self.assertEqual(self.snapshot(self.target), done)

    def test_checkpoint_and_resume_never_double_count(self):
        first = self.derive(max_resources=1)
        self.assertEqual(
            (first["derived_count"], first["pending_count"]), (1, 2)
        )
        self.assertEqual(first["unverified_candidate_count"], 2)
        proofs = self.snapshot(self.target / "derivations")
        self.assertEqual(self.derive(max_resources=1)["derived_count"], 1)
        self.assertEqual(self.derive()["status"], "completed")
        self.assertEqual(self.derive()["derived_count"], 0)
        for path, data in proofs.items():
            self.assertEqual(
                (self.target / "derivations" / path).read_bytes(), data
            )

    def test_byte_limit_refuses_before_reading_a_body(self):
        original = private_io.read_file
        bodies = []

        def read(parent, name, **options):
            if name.endswith(".bin"):
                bodies.append(name)
            return original(parent, name, **options)

        with patch.object(private_io, "read_file", side_effect=read):
            with self.assertRaisesRegex(
                derivation.DerivationError, "budget_exhausted"
            ):
                self.derive(max_bytes=1)
        self.assertEqual(bodies, [])
        self.assertEqual(list((self.target / "profiles").iterdir()), [])

    def test_deadline_refuses_before_target_publication(self):
        with patch.object(derivation.time, "monotonic", side_effect=[0, 1]):
            with self.assertRaisesRegex(
                derivation.DerivationError, "deadline_exceeded"
            ):
                self.derive(wall_seconds=1)
        self.assertEqual(list((self.target / "profiles").iterdir()), [])

    def test_invalid_numeric_limits_refuse_before_state_io(self):
        variants = (
            {"max_resources": True},
            {"max_resources": 21},
            {"max_bytes": 0},
            {"max_bytes": derivation.MAX_BYTES + 1},
            {"wall_seconds": True},
            {"wall_seconds": 301},
        )
        for options in variants:
            with (
                self.subTest(options=options),
                patch.object(batches, "_state") as state,
            ):
                with self.assertRaisesRegex(
                    derivation.DerivationError, "options_invalid"
                ):
                    self.derive(**options)
                state.assert_not_called()

    def test_a_late_proof_cannot_publish_a_profile(self):
        publish = controller._publish
        with patch.object(derivation.time, "monotonic", return_value=0) as now:

            def finish_late(fd, name, value):
                publish(fd, name, value)
                if name != "tool.json":
                    now.return_value = 1

            with (
                patch.object(controller, "_publish", finish_late),
                self.assertRaisesRegex(
                    derivation.DerivationError, "deadline_exceeded"
                ),
            ):
                self.derive(wall_seconds=1)
        self.assertEqual([], list((self.target / "profiles").iterdir()))
        self.assertEqual([], list((self.target / "outcomes").iterdir()))

    def test_a_late_profile_cannot_commit_an_outcome(self):
        publish = controller.publish_profile
        with patch.object(derivation.time, "monotonic", return_value=0) as now:

            def finish_late(*args):
                digest = publish(*args)
                now.return_value = 1
                return digest

            with (
                patch.object(controller, "publish_profile", finish_late),
                self.assertRaisesRegex(
                    derivation.DerivationError, "deadline_exceeded"
                ),
            ):
                self.derive(wall_seconds=1)
        self.assertEqual([], list((self.target / "outcomes").iterdir()))

    def test_a_late_export_cannot_report_completion(self):
        export = batches._export
        with patch.object(derivation.time, "monotonic", return_value=0) as now:

            def finish_late(*args):
                result = export(*args)
                now.return_value = 1
                return result

            with (
                patch.object(batches, "_export", finish_late),
                self.assertRaisesRegex(
                    derivation.DerivationError, "deadline_exceeded"
                ),
            ):
                self.derive(wall_seconds=1)

    def test_a_late_derivation_stops_before_the_revision_check(self):
        execute = derivation._execute
        with patch.object(derivation.time, "monotonic", return_value=0) as now:

            def finish_late(*args):
                result = execute(*args)
                now.return_value = 1
                derivation.require_clean_revision.side_effect = AssertionError
                return result

            with (
                patch.object(derivation, "_execute", finish_late),
                self.assertRaisesRegex(
                    derivation.DerivationError, "deadline_exceeded"
                ),
            ):
                self.derive(wall_seconds=1)

    def test_twenty_resource_limit_uses_fixed_target_order(self):
        self.ids = [
            f"{i:08x}-1111-4111-8111-111111111111" for i in range(1, 22)
        ]
        base = self.rows[0]
        self.rows = [
            dict(
                base,
                id=f"{n + 1:08x}-0000-4000-8000-000000000000",
                name="water-" + str(n),
                resources=[
                    self.resource(i)
                    for i in range(start, min(start + 3, len(self.ids)))
                ],
            )
            for n, start in enumerate(range(0, len(self.ids), 3))
        ]
        self.write(self.selection, self.ids)
        self.a, self.b = self.build("8"), self.build("9")
        self.origin, self.target = (
            self.root / "large-origin",
            self.root / "large-target",
        )
        self.aplan, self.bplan = (
            self.prepare(self.a, self.origin),
            self.prepare(self.b, self.target),
        )
        with (
            patch.object(source.time, "time", return_value=100),
            patch.object(source, "fetch", side_effect=self.fetch),
            patch.object(extractor, "build_image", return_value=IMAGE),
            patch.object(extractor, "extract", side_effect=self.parse),
        ):
            batches.run(self.a["bundle_path"], self.origin, self.aplan)
            batches.run(self.a["bundle_path"], self.origin, self.aplan)
        report = self.derive()
        self.assertEqual(
            (report["derived_count"], report["pending_count"]), (20, 1)
        )
        self.assertFalse(
            (self.target / "outcomes" / (self.ids[-1] + ".json")).exists()
        )
        self.assertEqual(self.derive()["status"], "completed")
