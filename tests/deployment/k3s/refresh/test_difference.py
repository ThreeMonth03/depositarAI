"""An approval covers one source change or one pair of catalogs."""

import json
import sys
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest

from depositarai import eligibility, private_io
from depositarai.catalog import policy, steps
from depositarai.catalog.build import identity
from depositarai.operations import refresh_policy, withdrawals
from depositarai.operations.catalog import build_index, build_inputs
from depositarai.operations.cli import main as run_command
from depositarai.operations.deployment.refresh import (
    candidate,
    cluster,
    difference,
    preflight,
    prepare,
    record,
    retirement,
    status,
)
from depositarai.operations.deployment.refresh import visibility as watchdog
from depositarai.operations.metadata_sync import ckan, scan_pair, visibility
from tests.metadata_sync.fixtures import keyset_page
from tests.support.handbook import PAGES

from . import stand_in_site
from .stand_in_site import (
    EXTENT_A,
    EXTENT_B,
    RefreshFixture,
)

GONE = 25


@pytest.mark.parametrize("settings", [None, {"root": "/nonexistent"}, {}])
def test_wrong_settings_give_advice(tmp_path, monkeypatch, capsys, settings):
    config = tmp_path / "refresh-settings.json"
    if settings is not None:
        config.write_text(json.dumps(settings))
    monkeypatch.setattr(sys, "argv", ["k3s-difference", str(config)])
    assert difference.main() == 1
    assert capsys.readouterr() == ("", difference.UNREADABLE + "\n")


@pytest.mark.parametrize("words", [[], ["--accept", "0" * 64]])
@pytest.mark.parametrize(
    "damaged",
    ['{"a": {"accepted_until": "PRIVATE"}}', '["PRIVATE"]', '{"PRIVATE'],
)
def test_the_command_keeps_a_file_that_it_cannot_read(
    tmp_path, monkeypatch, capsys, caplog, damaged, words
):
    tmp_path.chmod(0o700)
    found = tmp_path / difference.FILE
    found.write_text(damaged)
    found.chmod(0o600)
    config = tmp_path / "refresh-settings.json"
    config.write_text(json.dumps({"root": str(tmp_path)}))
    monkeypatch.setattr(sys, "argv", ["k3s-difference", str(config), *words])
    assert difference.main() == 1
    assert capsys.readouterr() == ("", difference.UNREADABLE + "\n")
    assert not caplog.text
    assert found.read_text() == damaged


class ShortScanTests(unittest.TestCase):
    def test_every_missing_dataset_needs_its_own_confirmation(self):
        with (
            patch.object(withdrawals, "MAX_CONFIRMATIONS", 2),
            patch.object(difference.transport, "Pace") as pace,
            patch.object(ckan, "SITE", SimpleNamespace(filter="parks")),
        ):
            fetch = pace.return_value.fetch

            def check(*keys):
                return difference._confirmed_missing(set(keys), 1, frozenset())

            fetch.side_effect = [visibility.PRIVATE, visibility.NOT_FOUND]
            self.assertEqual(
                ({"a": visibility.PRIVATE, "b": visibility.NOT_FOUND}, True),
                check("a", "b"),
            )
            fetch.side_effect = [visibility.PRIVATE, visibility.NOT_FOUND]
            self.assertFalse(check("a", "b", "c")[1])
            fetch.side_effect = [visibility.PUBLIC, True, visibility.UNKNOWN]
            self.assertFalse(check("a", "b")[1])
            fetch.side_effect = [visibility.PUBLIC, True]
            self.assertEqual(({}, True), check("a"))
            fetch.side_effect = [visibility.UNKNOWN, True]
            self.assertFalse(check("a")[1])
            self.assertEqual(10, fetch.call_count)
            with patch.object(ckan, "SITE", SimpleNamespace(filter="")):
                fetch.side_effect = [visibility.PUBLIC]
                self.assertFalse(check("a")[1])

    def test_two_hundred_changes_and_one_confirmed_removal(self):
        diff = {
            "status": "review_required",
            "added": [],
            "changed": [
                {"dataset_id": str(i), "after_state": "a" * 64}
                for i in range(200)
            ],
            "missing": ["gone"],
            "review_reasons": [],
        }
        with (
            patch.object(difference, "accepted", return_value=set()),
            patch.object(
                difference, "_listed", return_value=({}, eligibility.EMPTY)
            ),
            patch.object(difference.transport, "Pace") as pace,
            patch.object(watchdog, "publish_missing") as publish,
        ):
            pace.return_value.fetch.return_value = visibility.NOT_FOUND
            result = difference.review(
                SimpleNamespace(deadline=1),
                {"root": "fixture"},
                {},
                diff,
                None,
            )
            self.assertEqual("changed", result["status"])
            self.assertEqual(
                {"gone": visibility.NOT_FOUND}, publish.call_args.args[-1]
            )

    def test_accepted_absences_over_the_budget_can_proceed(self):
        missing = [str(i) for i in range(101)]
        diff = {
            "status": "review_required",
            "added": [],
            "changed": [],
            "missing": missing,
            "review_reasons": [],
        }
        with (
            patch.object(
                difference,
                "accepted",
                return_value=set(dict.fromkeys(missing).items()),
            ),
            patch.object(
                difference, "_listed", return_value=({}, eligibility.EMPTY)
            ),
            patch.object(difference.transport, "Pace") as pace,
            patch.object(ckan, "SITE", SimpleNamespace(filter="parks")),
            patch.object(watchdog, "publish_missing") as publish,
        ):
            fetch = pace.return_value.fetch
            fetch.side_effect = [visibility.PUBLIC] * 99 + [visibility.PRIVATE]
            result = difference.review(
                SimpleNamespace(deadline=1),
                {"root": "fixture"},
                {},
                diff,
                None,
            )
            self.assertEqual("changed", result["status"])
            self.assertEqual(100, fetch.call_count)
            publish.assert_called_once()
            self.assertEqual(
                {sorted(missing)[99]: visibility.PRIVATE},
                publish.call_args.args[-1],
            )

    def test_approval_still_checks_for_withdrawals(self):
        diff = {
            "status": "review_required",
            "added": [],
            "changed": [],
            "missing": ["a"],
            "review_reasons": [],
        }
        cluster = SimpleNamespace(deadline=1)
        with (
            patch.object(difference, "accepted", return_value={("a", None)}),
            patch.object(
                difference, "_listed", return_value=({}, eligibility.EMPTY)
            ),
            patch.object(
                difference, "_confirmed_missing", return_value=({}, True)
            ) as confirm,
        ):
            result = difference.review(
                cluster, {"root": "fixture"}, {}, diff, None
            )
            self.assertEqual("changed", result["status"])
            confirm.assert_called_once_with({"a"}, 1, frozenset({"a"}))

    def test_only_unconfirmed_removals_need_another_source_request(self):
        diff = {
            "status": "review_required",
            "added": [],
            "changed": [],
            "missing": ["a"],
            "review_reasons": [],
        }
        with (
            patch.object(difference, "accepted", return_value=set()),
            patch.object(
                difference,
                "_listed",
                return_value=(
                    {},
                    SimpleNamespace(
                        ids={"a"},
                        datasets={"a": {"evidence": visibility.PRIVATE}},
                    ),
                ),
            ),
            patch.object(difference, "_confirmed_missing") as confirm,
        ):
            cluster = SimpleNamespace(deadline=1)
            result = difference.review(
                cluster, {"root": "fixture"}, {}, diff, None
            )
            self.assertEqual("changed", result["status"])
            confirm.assert_not_called()
            diff["review_reasons"] = ["dataset_count_more_than_doubled"]
            diff["missing"] = ["b"]
            result = difference.review(
                cluster, {"root": "fixture"}, {}, diff, None
            )
            self.assertEqual("refresh_count_anomaly", result["reason"])
            confirm.assert_not_called()


class DifferenceFixture(RefreshFixture):
    def night(self, day):
        """Run the timer of one night, and return the last line of its log."""
        self.set_window(day)
        return self.run_cli("--record-scheduled-result")[1]

    def command(self, *args):
        output = StringIO()
        arguments = [str(self.root / "config.json"), *args]
        with (
            patch.object(sys, "argv", ["cli", "k3s-difference", *arguments]),
            redirect_stdout(output),
        ):
            code = run_command()
        return code, json.loads(output.getvalue())

    def accept(self, result):
        code, report = self.command("--accept", result["difference"])
        self.assertEqual((0, "accepted"), (code, report["status"]))


class RecipeRetirementTests(DifferenceFixture):
    seed_producer = policy.recipe_source_identity(3)

    @classmethod
    def setUpClass(cls):
        with patch.object(steps, "STEPS", steps.STEPS[:-1]):
            super().setUpClass()

    def setUp(self):
        super().setUp()
        self.use_patch(
            scan_pair, "operator_time", lambda: self.wall.timestamp()
        )
        with (
            patch.object(steps, "STEPS", steps.STEPS[:-1]),
            patch.object(identity, "RECIPE_VERSION", 3),
            patch.object(prepare, "RECIPE_VERSION", 3),
            patch.object(candidate, "RECIPE_VERSION", 3),
            patch.object(build_inputs, "RECIPE_VERSION", 3),
        ):
            self.assertEqual("refreshed", self.night(15)["status"])
        self.extent(EXTENT_A)
        self.assertEqual("refreshed", self.night(16)["status"])
        self.before = self.state()
        self.old = self.before["previous"]
        self.index = preflight.catalog_index_name(self.old)
        self.extent(EXTENT_B)

    def restore(self):
        # The fixture uses one Pod address for every non-seed candidate.
        slot = self.old["slot"]
        self.manifests[slot] = self.manifests.pop(slot)
        code, result = self.run_cli("--use-previous")
        self.assertEqual((0, "restored"), (code, result["status"]))

    def test_pause_keeps_both_slots_and_raises_the_alarm(self):
        bundles = self.root / "cache/bundles"
        paths = set(bundles.iterdir())
        indexes = set(self.indexes)
        for day in (17, 24):
            self.set_window(day)
            code, result = self.run_cli("--record-scheduled-result")
            self.assertIn(self.index, self.indexes)
            self.assertEqual((1, "paused"), (code, result["status"]))
            self.assertEqual("refresh_recipe_changed", result["reason"])
            self.assertEqual(self.before, self.state())
            self.assertEqual(self.before["active"]["slot"], self.routed)
            self.assertEqual(indexes, set(self.indexes))
            self.assertEqual(paths, set(bundles.iterdir()))
            self.assertIn("k3s-difference", result["next_step"])
            for slot in ("previous", "active"):
                self.assertEqual(
                    self.before[slot]["catalog_day"],
                    result["catalogs"][slot]["catalog_day"],
                )
            record_file = json.loads(
                (self.root / "last-run.json").read_bytes()
            )
            self.assertEqual(result["reason"], record_file["reason"])
            self.assertEqual(result["next_step"], record_file["next_step"])
            self.assertNotIn("catalogs", record_file)
            with patch.object(
                status, "STATUS_FILE", self.root / "last-run.json"
            ):
                self.assertEqual("refresh_failed", status.check())
        _, shown = self.command()
        [entry] = shown["differences"]
        self.assertEqual(result["difference"], entry["difference"])
        self.assertEqual(result["catalogs"], entry["catalogs"])
        self.assertEqual(3, entry["catalogs"]["previous"]["recipe"])
        self.assertEqual(
            identity.RECIPE_VERSION, entry["catalogs"]["active"]["recipe"]
        )

    def test_the_update_guide_links_the_pause_to_its_approval(self):
        result = self.night(17)
        text = (PAGES / "update-the-site.md").read_text()
        section = text.split("After the first refresh", 1)[1]
        bullet = section.split(result["reason"], 1)[1].split("\n-", 1)[0]
        self.assertIn("nightly-refresh.md#it-has-paused", bullet)

    def test_an_older_copy_without_a_day_still_needs_approval(self):
        previous = dict(self.old)
        del previous["catalog_day"]
        result = difference.review_retirement(
            self.root,
            previous,
            self.before["active"],
            3,
            identity.RECIPE_VERSION,
        )
        self.assertEqual("paused", result["status"])
        self.assertIsNone(result["catalogs"]["previous"]["catalog_day"])
        _, shown = self.command()
        [entry] = shown["differences"]
        self.assertEqual(result["difference"], entry["difference"])
        self.assertEqual(result["catalogs"], entry["catalogs"])

    def test_only_the_approved_pair_can_be_retired(self):
        paused = self.night(17)
        self.accept(paused)
        self.assertFalse(difference.accepted(self.root))
        self.assertEqual("refreshed", self.night(18)["status"])
        self.assertNotIn(self.index, self.indexes)
        self.assertEqual(self.before["active"], self.state()["previous"])

    def test_approval_for_another_active_catalog_does_not_cover_this_one(self):
        other = {
            **self.before["active"],
            "manifest": self.cfg["seed"]["manifest"],
        }
        earlier = difference.review_retirement(
            self.root, self.old, other, 3, identity.RECIPE_VERSION
        )
        self.accept(earlier)
        result = self.night(17)
        self.assertEqual("paused", result["status"])
        self.assertNotEqual(earlier["difference"], result["difference"])
        self.assertIn(self.index, self.indexes)
        self.assertEqual(self.before, self.state())

    def test_an_expired_approval_keeps_the_previous_catalog(self):
        self.accept(self.night(17))
        self.assertEqual("paused", self.night(19)["status"])
        self.assertIn(self.index, self.indexes)

    def test_approval_does_not_waive_the_limit_for_changed_datasets(self):
        retirement = self.night(17)
        self.accept(retirement)
        self.rows[0]["groups"] = [{"name": "new"}]
        with patch.object(refresh_policy, "DEFAULT_MAX_CHANGED", 0):
            result = self.night(18)
        self.assertEqual("refresh_changed_limit", result["reason"])
        self.assertIn(self.index, self.indexes)
        self.accept(result)
        self.accept(retirement)
        self.assertEqual("refreshed", self.night(19)["status"])

    def test_unknown_previous_recipe_needs_approval(self):
        manifest = {"builder": {"source_sha256": "0" * 64}}
        with patch.object(
            retirement, "bundle_manifest", return_value=manifest
        ):
            result = retirement.review(self.cfg, self.before, None)
        self.assertEqual("refresh_recipe_changed", result["reason"])

    def test_returning_to_the_older_recipe_needs_no_retirement_approval(self):
        paused = self.night(17)
        self.accept(paused)
        # A return switches the pair while the approval is still valid.
        self.restore()
        self.assertEqual("resumed", self.run_cli("--resume")[1]["status"])
        switched = self.state()
        result = self.night(18)
        self.assertEqual("refreshed", result["status"])
        self.assertEqual(switched["active"], self.state()["previous"])
        self.assertNotIn(
            preflight.catalog_index_name(switched["previous"]), self.indexes
        )
        self.assertTrue(
            record.rejected(self.state(), switched["previous"]["bundle_id"])
        )

    def test_withdrawal_during_pause_applies_to_both_slots(self):
        self.assertEqual("paused", self.night(17)["status"])
        key = self.rows[0]["id"]
        with (
            patch.object(watchdog, "time", self.time),
            patch.object(watchdog, "publish") as publish,
        ):
            result = watchdog.run(self.cfg, watchdog.WITHDRAW, key)
        self.assertEqual("withdrawn", result["status"])
        self.withdrawn = publish.call_args.args[3]
        for slot in ("active", "previous"):
            deployment = record.api_name(self.before[slot]["slot"])
            spec = self.standbys[deployment]["spec"]
            name = cluster.withdrawal_list(spec)
            listed = self.cluster.get("configmap", name)
            self.assertIn(
                key,
                eligibility.parse(
                    listed["data"][eligibility.FILE_NAME].encode()
                ).ids,
            )
        self.restore()
        self.assertNotIn(key, self.downloaded())


class NightlyDifferenceTests(DifferenceFixture):
    document_count = 45

    def setUp(self):
        super().setUp()
        self.use_patch(
            visibility, "dataset_state", return_value=visibility.NOT_FOUND
        )

    def assert_paused(self, result, reason):
        self.assertEqual(
            ("paused", reason), (result["status"], result["reason"])
        )
        self.assertEqual("seed", self.routed)
        self.assertEqual([], self.patches)
        self.assertEqual({self.seed.index}, self.indexes.keys())

    def test_one_approval_lets_a_large_removal_through(self):
        removed = self.rows[:GONE]
        del self.rows[:GONE]
        paused = self.night(15)
        self.assert_paused(paused, "refresh_missing_limit")
        self.assertIn("k3s-difference", paused["next_step"])
        record = json.loads((self.root / "last-run.json").read_bytes())
        self.assertEqual(paused["reason"], record["reason"])
        self.assertEqual(paused["next_step"], record["next_step"])

        _, shown = self.command()
        [found] = shown["differences"]
        self.assertEqual(paused["difference"], found["difference"])
        self.assertEqual((GONE, 0), (found["missing"], found["changed"]))
        examples = {row["id"]: row["title"] for row in removed}
        self.assertEqual(5, len(found["examples"]))
        self.assertLessEqual(found["examples"].items(), examples.items())
        self.assertIsNone(found["accepted_until"])

        self.accept(paused)
        self.assertEqual("refreshed", self.night(16)["status"])
        self.assertEqual(
            self.document_count - GONE, self.state()["active"]["documents"]
        )

    def test_accept_public_absence_only_for_the_named_dataset(self):
        missing = self.rows.pop()["id"]
        with patch.object(
            visibility, "dataset_state", return_value=visibility.PUBLIC
        ):
            paused = self.night(15)
            self.assert_paused(paused, "refresh_unconfirmed_missing")
            self.assertIn("k3s-difference", paused["next_step"])
            self.accept(paused)
            self.rows.pop()
            second = self.night(16)
            self.assert_paused(second, "refresh_unconfirmed_missing")
            self.assertNotEqual(paused["difference"], second["difference"])
            self.accept(second)
            self.assertEqual("refreshed", self.night(17)["status"])
            self.assertNotIn(missing, self.withdrawn)

    def test_an_approval_covers_nothing_that_happens_later(self):
        del self.rows[:21]
        self.accept(self.night(15))
        del self.rows[:21]
        self.assert_paused(self.night(16), "refresh_missing_limit")

    def test_a_damaged_file_accepts_nothing_and_is_written_again(self):
        del self.rows[:GONE]
        self.accept(self.night(15))
        path = self.root / difference.FILE
        path.write_bytes(path.read_bytes()[:-9])
        paused = self.night(16)
        self.assert_paused(paused, "refresh_missing_limit")
        self.accept(paused)
        self.assertEqual("refreshed", self.night(17)["status"])

    def test_an_approval_ends_by_itself(self):
        del self.rows[:GONE]
        self.accept(self.night(15))
        self.assert_paused(self.night(17), "refresh_missing_limit")

    @patch.object(refresh_policy, "DEFAULT_MAX_CHANGED", 2)
    def test_changed_datasets_are_accepted_as_they_were_found(self):
        def change(name):
            for row in self.rows[:3]:
                row["groups"] = [{"name": name}]

        change("first")
        self.accept(self.night(15))
        change("second")
        paused = self.night(16)
        self.assert_paused(paused, "refresh_changed_limit")
        self.accept(paused)
        self.assertEqual("refreshed", self.night(17)["status"])

    @patch.object(refresh_policy, "DEFAULT_MAX_CHANGED", 2)
    def test_an_approval_covers_only_the_location_as_it_was_found(self):
        def move(*point):
            for row in self.rows[:3]:
                row["spatial"] = {"type": "Point", "coordinates": point}

        move(121.3, 24.57)
        self.accept(self.night(15))
        # The text stays the same, so the document does, too.
        move(121.4, 24.57)
        paused = self.night(16)
        self.assert_paused(paused, "refresh_changed_limit")
        self.accept(paused)
        self.assertEqual("refreshed", self.night(17)["status"])

    @patch.object(build_index, "ALWAYS_ALLOWED", 0)
    def test_too_many_new_texts_need_a_new_index(self):
        for row in self.rows[:3]:
            row["title"] += " (revised)"
        result = self.night(15)
        code = "catalog_datasets_to_embed_limit"
        self.assertEqual(
            ("failed", code), (result["status"], result["error_code"])
        )
        self.assertIn("build a new index", result["next_step"])
        record = json.loads((self.root / "last-run.json").read_bytes())
        self.assertEqual(
            (code, result["next_step"]),
            (record["reason"], record["next_step"]),
        )
        self.assertEqual("seed", self.routed)

    def test_datasets_that_the_hourly_check_confirmed_are_not_missing(self):
        removed = [row["id"] for row in self.rows[:GONE]]
        del self.rows[:GONE]
        self.withdrawn = {
            key: {"evidence": "manual", "observed_at": "2026-12-15T18:05:00Z"}
            for key in removed
        }
        self.assert_paused(self.night(15), "refresh_missing_limit")
        for entry in self.withdrawn.values():
            entry["evidence"] = visibility.PRIVATE
        self.assertEqual("refreshed", self.night(16)["status"])

    def test_an_empty_source_changes_nothing(self):
        self.rows.clear()
        result = self.night(15)
        self.assertEqual(
            ("failed", "source_incomplete"),
            (result["status"], result["error_code"]),
        )
        self.assertEqual("seed", self.routed)

    def test_without_approval_every_night_pauses(self):
        del self.rows[:GONE]
        first = self.night(15)
        code, report = self.command("--accept", "0" * 12)
        self.assertEqual((1, "unknown"), (code, report["status"]))
        with private_io.locked_directory(self.root):
            code, report = self.command()
        self.assertEqual((1, "refresh_lock_busy"), (code, report["reason"]))
        second = self.night(16)
        self.assert_paused(second, "refresh_missing_limit")
        self.assertEqual(first["difference"], second["difference"])


class IncompleteListTests(RefreshFixture):
    """A list that is too short or too long hides no public dataset."""

    def overcount(self):
        page_for = keyset_page

        def short_page(rows, after, limit):
            page = page_for(rows, after, limit)
            if after is None:
                page["count"] += 1
            return page

        self.use_patch(stand_in_site, "keyset_page", short_page)
        return self.use_patch(visibility, "dataset_state")

    def test_exact_counts_cannot_hide_a_public_dataset(self):
        missing = self.rows.pop()["id"]
        lookup = self.use_patch(
            visibility, "dataset_state", return_value=visibility.PUBLIC
        )
        result = self.run_window()
        self.assertEqual("paused", result["status"])
        self.assertEqual("refresh_unconfirmed_missing", result["reason"])
        self.assertEqual(missing, lookup.call_args.args[0])
        self.assertFalse(self.withdrawn)
        self.assertFalse(self.patches)

    def test_short_scans_keep_public_datasets_until_confirmed(self):
        missing = self.rows.pop()["id"]
        lookup = self.overcount()
        for day, answer in enumerate(
            [visibility.PUBLIC, visibility.UNKNOWN], 15
        ):
            if answer == visibility.UNKNOWN:
                self.withdrawn[missing] = {
                    "evidence": "manual",
                    "observed_at": "2026-12-15T18:05:00Z",
                }
            lookup.return_value = answer
            self.set_window(day)
            code, result = self.run_cli()
            self.assertEqual((1, "paused"), (code, result["status"]))
            self.assertEqual("refresh_unconfirmed_missing", result["reason"])
            self.assertEqual(8, self.state()["active"]["documents"])
        self.assertEqual([], self.patches)
        lookup.return_value = visibility.NOT_FOUND
        self.set_window(17)
        code, result = self.run_cli()
        self.assertEqual((0, "refreshed"), (code, result["status"]))
        self.assertEqual(7, self.state()["active"]["documents"])
        self.assertEqual(missing, lookup.call_args.args[0])

    def test_overcount_alone_does_not_stop_the_refresh(self):
        lookup = self.overcount()
        self.assertEqual("refreshed", self.run_window()["status"])
        lookup.assert_not_called()

    def test_short_scans_check_membership_under_the_site_filter(self):
        missing = self.rows.pop()
        self.overcount().return_value = visibility.PUBLIC
        site = replace(ckan.SITE, filter="organization:parks")
        self.use_patch(ckan, "SITE", site)
        query = self.use_patch(
            ckan,
            "_fetch_result",
            return_value={"count": 1, "results": [missing]},
        )
        self.assertEqual("paused", self.run_window()["status"])
        query.return_value = {"count": 0, "results": []}
        self.assertEqual("refreshed", self.run_window(16)["status"])
        self.assertFalse(self.withdrawn)
        params = parse_qs(urlsplit(query.call_args.args[0].full_url).query)
        self.assertEqual(
            [f"organization:parks AND id:{missing['id']}"], params["fq"]
        )

    def test_short_scans_use_hourly_confirmation_without_another_lookup(self):
        missing = self.rows.pop()["id"]
        self.withdrawn[missing] = {
            "evidence": visibility.PRIVATE,
            "observed_at": "2026-12-15T18:05:00Z",
        }
        lookup = self.overcount()
        self.assertEqual("refreshed", self.run_window()["status"])
        lookup.assert_not_called()
