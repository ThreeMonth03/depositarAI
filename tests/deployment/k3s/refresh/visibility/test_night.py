"""A dataset that is no longer public stays hidden through a refresh."""

import json
from pathlib import Path
from unittest.mock import patch

from depositarai import eligibility, private_io
from depositarai.api.conversation.overview import evidence
from depositarai.api.retrieval import index
from depositarai.api.shared.catalog import (
    catalog_display_metadata,
    withdrawals,
)
from depositarai.api.shared.config import Settings
from depositarai.catalog.bundle import CatalogBundle
from depositarai.operations.deployment.refresh import export as refresh_export
from depositarai.operations.deployment.refresh import (
    prepare,
    record,
)
from depositarai.operations.deployment.refresh import run as refresh
from depositarai.operations.deployment.refresh import visibility as watchdog
from depositarai.operations.metadata_sync import (
    scan_pair,
    sync,
    visibility,
)
from depositarai.serialization import canonical_json
from tests.deployment.k3s.refresh.stand_in_site import (
    EXTENT_A,
    REVISION,
    RefreshFixture,
)


class NightlyVisibilityTests(RefreshFixture):
    def check_return(self, expected, *, waiting=0, status="checked"):
        key = self.rows[0]["id"]
        result = self.check_public()
        self.assertEqual(status, result["status"])
        self.assertEqual(expected, key in self.withdrawn)
        self.assertEqual(waiting, result["waiting_for_refresh"])

    def withdraw_first(self):
        self.set_window()
        self.time.time.side_effect = lambda: self.wall.timestamp()
        self.use_patch(scan_pair, "operator_time", self.time.time)
        self.withdrawn[self.rows[0]["id"]] = {
            "evidence": "private",
            "observed_at": "2026-12-15T18:00:00Z",
        }

    def test_night_hour_and_return_keep_a_private_dataset_hidden(self):
        self.set_window()
        key = self.rows.pop()["id"]
        lookup = self.use_patch(
            visibility, "dataset_state", return_value=visibility.PRIVATE
        )
        self.assertFalse(self.withdrawn)
        self.assertEqual("refreshed", self.run_cli()[1]["status"])
        self.assertEqual(key, lookup.call_args.args[0])
        self.assertNotIn(key, self.downloaded())
        self.assertEqual("checked", self.check_public()["status"])
        self.assertEqual(
            "restored", self.run_cli("--use-previous")[1]["status"]
        )
        self.assertNotIn(key, self.downloaded())
        self.assertEqual("private", self.withdrawn[key]["evidence"])

    def test_failed_withdrawal_stops_before_switching(self):
        self.set_window()
        self.rows.pop()
        self.use_patch(
            visibility, "dataset_state", return_value=visibility.NOT_FOUND
        )
        with patch.object(watchdog, "publish", side_effect=OSError):
            self.assertEqual("failed", self.run_cli()[1]["status"])
        self.assertEqual("seed", self.routed)
        self.assertFalse(self.patches)

    def test_resume_and_repeat_keep_the_first_withdrawal(self):
        self.set_window()
        removed, manual = (self.rows.pop()["id"] for _ in range(2))
        self.withdrawn[manual] = {
            "evidence": "manual",
            "observed_at": "2026-12-15T18:00:00Z",
        }
        self.withdrawal_data[eligibility.CHECKED_AT] = "1"
        lookup = self.use_patch(
            visibility, "dataset_state", return_value=visibility.NOT_FOUND
        )
        with patch.object(prepare, "build_candidate", side_effect=OSError):
            self.assertEqual("failed", self.run_cli()[1]["status"])
        self.assertEqual("seed", self.routed)
        self.assertEqual("manual", self.withdrawn[manual]["evidence"])
        self.assertEqual("not_found", self.withdrawn[removed]["evidence"])
        self.assertEqual("1", self.withdrawal_data[eligibility.CHECKED_AT])
        self.assertEqual("resumed", self.run_cli("--resume")[1]["status"])
        self.set_window(16)
        self.assertEqual("refreshed", self.run_cli()[1]["status"])
        self.assertEqual(2, self.withdrawal_version)
        self.assertEqual(3, lookup.call_count)
        self.assertNotIn(removed, self.downloaded())

    def test_return_to_previous_cannot_show_withdrawn_text(self):
        self.withdraw_first()
        key = self.rows[0]["id"]
        self.rows[0]["notes"] = "New public description"
        self.assertEqual("refreshed", self.run_cli()[1]["status"])
        report = self.check_public()
        code, result = self.run_cli("--use-previous")
        self.assertEqual((0, "restored"), (code, result["status"]))
        active = self.state()["active"]
        settings = Settings(
            REVISION,
            active["manifest"],
            Path(active["bundle_path"]),
            Path(self.cfg["api_key"]),
            eligibility_root=self.root,
        )
        bundle = CatalogBundle.load(
            settings.bundle_path,
            expected_manifest_sha256=settings.manifest_sha256,
        )
        self.assertEqual("Public dataset metadata", bundle.by_id[key]["notes"])
        data = self.cluster.get("configmap", "eligibility-fixture")["data"]
        path = self.root / eligibility.FILE_NAME
        path.write_text(data[eligibility.FILE_NAME])
        with self.subTest("search"):
            excluded = withdrawals(settings).ids
            with (
                patch.object(index, "load_binding"),
                patch.object(index, "service_address"),
                patch.object(index.ssl, "create_default_context"),
            ):
                client = index.IndexClient(bundle, excluded)
            self.assertEqual(
                {"bool": {"must_not": [{"ids": {"values": [key]}}]}},
                client.dataset_filter,
            )
        with self.subTest("download"):
            self.assertNotIn(key, self.downloaded())
        with self.subTest("summary"):
            with self.assertRaises(eligibility.EligibilityError):
                evidence.select_datasets([key], bundle, settings)
        self.assertEqual(1, report["waiting_for_refresh"])

    def test_identical_text_can_return_after_one_changed_night(self):
        self.withdraw_first()
        self.rows[1]["notes"] = "Another change"
        self.assertEqual("refreshed", self.run_window()["status"])
        self.check_return(False)

    def test_a_page_change_alone_keeps_the_old_copy_hidden(self):
        self.withdraw_first()
        key = self.rows[0]["id"]
        self.rows[0]["version"] = "2"
        self.assertEqual("refreshed", self.run_window()["status"])
        journal = self.state()
        old = watchdog.catalog_datasets(journal["previous"])[key]
        new = watchdog.catalog_datasets(journal["active"])[key]
        self.assertEqual(old.document, new.document)
        self.assertNotEqual(old.presentation, new.presentation)
        self.check_return(True, waiting=1)

    def test_changed_text_waits_for_the_routed_catalog(self):
        self.withdraw_first()
        self.rows[0]["notes"] = "New public description"
        self.check_return(True, waiting=1)
        self.assertEqual("refreshed", self.run_window()["status"])
        active = self.state()["active"]
        catalog = CatalogBundle.load(
            Path(active["bundle_path"]),
            expected_manifest_sha256=active["manifest"],
        )
        self.assertIn(
            "New public description", catalog.documents[0]["content"]
        )
        self.check_return(True, waiting=1)
        self.assertEqual("unchanged", self.run_window(day=16)["status"])
        self.check_return(True, waiting=1)
        self.rows[1]["notes"] = "Another change"
        self.assertEqual("refreshed", self.run_window(day=17)["status"])
        self.check_return(False)

    def test_unchanged_manual_refresh_allows_return(self):
        self.withdraw_first()
        self.extent(EXTENT_A)
        self.check_return(True, waiting=1)
        self.assertEqual("unchanged", self.run_window()["status"])
        self.check_return(False)

    def test_failed_night_after_comparison_keeps_withdrawal(self):
        self.withdraw_first()
        self.block_candidate_writes = False
        _, result = self.run_cli("--record-scheduled-result")
        self.assertEqual("failed", result["status"])
        self.assertEqual("2026-12-15", self.state()["day"])
        self.check_return(True, waiting=1)

    def test_missing_at_night_waits_for_the_next_catalog(self):
        self.withdraw_first()
        row = self.rows.pop(0)
        self.assertEqual("refreshed", self.run_window()["status"])
        self.rows.insert(0, row)
        self.check_return(True)
        self.assertEqual("refreshed", self.run_window(day=16)["status"])
        self.check_return(False)

    def test_only_a_new_file_size_reaches_the_routed_catalog(self):
        self.extent(EXTENT_A)
        file: dict[str, str | int] = {
            "name": "samples.csv",
            "format": "CSV",
            "size": 100,
        }
        self.rows[0]["resources"] = [file]
        self.assertEqual(self.run_window()["status"], "refreshed")
        file["size"] = 120
        result = self.run_window(day=16)
        self.assertEqual(result["status"], "refreshed")
        self.assertEqual(
            result["diff"], {"added": 0, "missing": 0, "changed": 1}
        )
        active = self.state()["active"]
        display = catalog_display_metadata(
            Path(active["bundle_path"]), active["manifest"]
        )
        [resource] = display[self.rows[0]["id"]]["resources"]
        self.assertEqual(resource["size"], 120)
        file["size"] = "120.0"
        self.assertEqual(self.run_window(day=17)["status"], "unchanged")

    def test_manual_withdrawal_after_failed_final_write(self):
        self.set_window()
        self.run_cli()
        journal = self.state()
        journal["pending"] = journal["active"]
        journal["active"] = journal.pop("previous")
        (self.root / record.STATE).write_text(json.dumps(journal))
        key = self.rows[0]["id"]
        with self.assertRaises(record.SlotPendingError):
            watchdog.run(self.cfg, watchdog.RESTORE, key)
        with (
            patch.object(watchdog, "time", self.time),
            patch.object(watchdog, "publish") as publish,
        ):
            result = watchdog.run(self.cfg, watchdog.WITHDRAW, key)
        self.assertEqual("withdrawn", result["status"])
        self.assertEqual("manual", publish.call_args.args[3][key]["evidence"])
        self.assertEqual(journal, self.state())

    def pending_switch(self):
        self.withdraw_first()
        self.run_cli()
        journal = self.state()
        journal["pending"] = journal["active"]
        journal["active"] = journal.pop("previous")
        journal["active"]["fetched_at"] = self.wall.timestamp()
        (self.root / record.STATE).write_bytes(canonical_json(journal))
        return journal

    def test_hourly_additions_on_either_side_of_a_pending_switch(self):
        journal = self.pending_switch()
        first, second = self.rows[:2]
        names = {row["name"] for row in self.rows} - {second["name"]}
        for side in ("active", "pending"):
            with self.subTest(side=side):
                self.routed = journal[side]["slot"]
                with (
                    patch.object(watchdog, "time", self.time),
                    patch.object(watchdog.withdrawals, "time", self.time),
                    patch.object(
                        visibility, "public_names", return_value=names
                    ),
                    patch.object(
                        visibility,
                        "dataset_state",
                        side_effect=["private", "public"],
                    ),
                    patch.object(watchdog, "publish") as publish,
                ):
                    result = watchdog.run(self.cfg, watchdog.CHECK)
                self.assertEqual("incomplete", result["status"])
                # Exit 1 alone would stop somebody who finishes the refresh.
                self.assertEqual("slot_pending", result["reason"])
                self.assertIn("Finish it", result["next_step"])
                self.assertIsNone(publish.call_args.kwargs["checked_at"])
                self.assertEqual(1, result["waiting_for_refresh"])
                listed = publish.call_args.args[3]
                self.assertEqual({first["id"], second["id"]}, listed.keys())
                self.assertEqual("private", listed[second["id"]]["evidence"])
                self.assertEqual(journal, self.state())
                with self.assertRaises(record.SlotPendingError):
                    watchdog.run(self.cfg, watchdog.RESTORE, first["id"])

    def test_hourly_check_refuses_different_lists_on_either_route(self):
        journal = self.pending_switch()
        pod = self.standbys[record.API]["spec"]["template"]["spec"]
        for item in pod["volumes"]:
            if item["name"] == "eligibility":
                item["configMap"]["name"] = "old-list"
        with patch.object(watchdog, "publish") as publish:
            for side in ("active", "pending"):
                self.routed = journal[side]["slot"]
                with self.assertRaisesRegex(ValueError, "verification_failed"):
                    watchdog.run(self.cfg, watchdog.CHECK)
            publish.assert_not_called()

    def test_hourly_check_before_the_pending_deployment_exists(self):
        journal = self.pending_switch()
        self.routed = journal["active"]["slot"]
        del self.standbys[record.api_name(journal["pending"]["slot"])]
        self.check_return(True, waiting=1, status="incomplete")

    def test_rollback_refuses_a_different_withdrawal_list(self):
        journal = self.pending_switch()
        self.routed = journal["pending"]["slot"]
        pod = self.standbys[record.API]["spec"]["template"]["spec"]
        [volume] = [
            item for item in pod["volumes"] if item["name"] == "eligibility"
        ]
        volume["configMap"]["name"] = "old-list"
        with self.assertRaisesRegex(ValueError, "verification_failed"):
            self.run_window(rollback=True)
        self.assertEqual(journal["pending"]["slot"], self.routed)
        self.assertEqual(journal, self.state())

    def test_hourly_check_covers_a_dataset_only_in_the_rollback_slot(self):
        removed = self.rows.pop()
        with patch.object(visibility, "dataset_state", return_value="private"):
            journal = self.pending_switch()
        # A dataset that only left the site's filter that night isn't listed.
        del self.withdrawn[removed["id"]]
        self.routed = journal["pending"]["slot"]
        names = {row["name"] for row in self.rows}
        data = {
            eligibility.CHECKED_AT: "123",
            eligibility.FILE_NAME: eligibility.encode(
                1, self.withdrawn
            ).decode(),
        }
        configmap = {
            "metadata": {
                "name": "eligibility-fixture",
                "uid": "uid",
                "resourceVersion": "1",
            },
            "data": data,
        }
        call = self.cluster.call

        def patch_list(verb, kind, *args, **options):
            if kind != "configmap":
                return call(verb, kind, *args, **options)
            if verb == "get":
                return configmap
            with self.assertRaises(BlockingIOError):
                with private_io.locked_directory(self.root):
                    self.fail("The hourly check lost its lock")
            for item in options["body"]:
                if item["op"] != "test":
                    data[item["path"].split("/")[-1]] = item["value"]
            self.withdrawn = eligibility.parse(
                data[eligibility.FILE_NAME].encode()
            ).datasets
            return None

        with (
            patch.object(self.cluster, "call", patch_list),
            patch.object(watchdog, "time", self.time),
            patch.object(watchdog.withdrawals, "time", self.time),
            patch.object(visibility, "public_names", return_value=names),
            patch.object(
                visibility, "dataset_state", side_effect=["private", "public"]
            ),
        ):
            result = watchdog.run(self.cfg, watchdog.CHECK)
        self.assertEqual("incomplete", result["status"])
        self.assertEqual("123", data[eligibility.CHECKED_AT])
        listed = eligibility.parse(data[eligibility.FILE_NAME].encode())
        self.assertEqual({self.rows[0]["id"], removed["id"]}, listed.ids)
        self.assertFalse(refresh_export.offered(self.root).exists())
        self.assertEqual(journal, self.state())
        self.assertEqual(
            "rolled_back", refresh.run(self.cfg, rollback=True)["status"]
        )
        self.assertEqual(journal["active"]["slot"], self.routed)
        self.assertIn(removed["id"], self.seed.documents)
        self.assertIn(removed["id"], self.withdrawn)
        refresh_export.replace_outdated(self.root / "config.json")
        self.assertNotIn(removed["id"], self.downloaded())

    def test_pending_return_keeps_the_old_description_hidden(self):
        self.withdraw_first()
        key = self.rows[0]["id"]
        self.rows[0]["notes"] = "New public description"
        self.assertEqual("refreshed", self.run_cli()[1]["status"])
        journal = self.state()
        journal.update(pending=journal["previous"], returning=1)
        (self.root / record.STATE).write_bytes(canonical_json(journal))
        old = journal["pending"]
        catalog = CatalogBundle.load(
            Path(old["bundle_path"]),
            expected_manifest_sha256=old["manifest"],
        )
        self.assertEqual(
            "Public dataset metadata", catalog.by_id[key]["notes"]
        )
        for side in ("active", "pending"):
            with self.subTest(side=side):
                self.routed = journal[side]["slot"]
                self.check_return(True, waiting=1, status="incomplete")
                self.assertEqual(journal, self.state())
        self.assertEqual(
            "rolled_back", refresh.run(self.cfg, rollback=True)["status"]
        )
        self.check_return(True, waiting=1)
        self.assertEqual(
            "restored", self.run_cli("--use-previous")[1]["status"]
        )
        self.assertEqual(old["slot"], self.routed)
        self.assertNotIn(key, self.downloaded())

    def test_visibility_requires_the_routed_catalog(self):
        self.cluster.deadline = self.tick + 60

        with private_io.locked_directory(self.root) as fd:
            for field, answer in (
                ("endpoints", []),
                (
                    "get",
                    {
                        "metadata": {"uid": "fixture"},
                        "spec": {"selector": {record.SLOT: "other"}},
                    },
                ),
            ):
                with patch.object(self.cluster, field, return_value=answer):
                    with self.assertRaises(ValueError):
                        watchdog.routed_inputs(self.cluster, self.cfg, fd)
            active = watchdog.routed_inputs(self.cluster, self.cfg, fd).active
        with self.assertRaises(ValueError):
            watchdog.catalog_datasets({**active, "bundle_id": "other"})

    def test_review_anomaly_pauses_before_creating_a_candidate(self):
        def flagged_sync(*args, **kwargs):
            report = self.sync_bundle(*args, **kwargs)
            report["diff"]["review_reasons"].append(
                "dataset_count_more_than_doubled"
            )
            return report

        self.withdraw_first()
        with patch.object(sync, "sync", side_effect=flagged_sync):
            code, report = self.run_cli()
        self.assertEqual(1, code)
        self.assertEqual("paused", report["status"])
        self.assertEqual("refresh_count_anomaly", report["reason"])
        self.assertEqual(1, report["diff"]["changed"])
        self.assert_rolled_back()
        self.assertEqual([], self.patches)
        self.assertEqual({self.seed.index: self.seed}, self.indexes)
        self.check_return(True, waiting=1)
