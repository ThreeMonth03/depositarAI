"""Exercise the k3s writer through its ConfigMap and source boundaries."""

import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from search import eligibility
from search.operations import withdrawals
from search.operations.deployment import k3s_refresh
from search.operations.deployment import k3s_visibility as watchdog
from search.operations.metadata import visibility

IDS = [f"00000000-0000-4000-8000-{n:012d}" for n in range(3)]
CATALOG = dict(zip(IDS, ("first", "second", "third"), strict=True))


class VisibilityTests(unittest.TestCase):
    def setUp(self):
        self.configmap = {
            "metadata": {
                "name": "eligibility-fixture",
                "uid": "fixture-uid",
                "resourceVersion": "12",
            },
            "data": {
                eligibility.FILE_NAME: eligibility.encode(0, {}).decode()
            },
        }
        self.cluster = SimpleNamespace(
            deadline=float("inf"),
            get=lambda *_: self.configmap,
            call=self.patch_configmap,
        )
        self.calls = []
        self.enterContext(patch.object(k3s_refresh, "exclusive"))
        self.enterContext(
            patch.object(k3s_refresh, "Cluster", return_value=self.cluster)
        )
        self.enterContext(
            patch.object(
                watchdog,
                "routed_inputs",
                return_value=({}, "eligibility-fixture"),
            )
        )
        self.enterContext(
            patch.object(watchdog, "catalog_datasets", return_value=CATALOG)
        )

    def patch_configmap(self, *args, body):
        self.assertEqual(
            ("patch", "configmap", "eligibility-fixture"), args[:3]
        )
        self.calls.append(body)
        for action in body:
            section, key = action["path"].strip("/").split("/")
            if action["op"] == "test":
                if self.configmap[section][key] != action["value"]:
                    raise subprocess.CalledProcessError(1, "kubectl")
            else:
                self.configmap[section][key] = action["value"]

    def check(self, names, answers):
        with (
            patch.object(visibility, "public_names", return_value=set(names)),
            patch.object(visibility, "dataset_state", side_effect=answers),
        ):
            return watchdog.run({"root": "fixture"}, watchdog.CHECK)

    def test_success_no_change_updates_freshness_without_changing_list(self):
        self.assertEqual("checked", self.check(CATALOG.values(), [])["status"])
        self.assertEqual(
            eligibility.encode(0, {}).decode(),
            self.configmap["data"][eligibility.FILE_NAME],
        )
        self.assertGreater(
            int(self.configmap["data"][eligibility.CHECKED_AT]), 0
        )
        self.assertEqual(
            ["/metadata/uid", "/metadata/resourceVersion", "/data/checked_at"],
            [action["path"] for action in self.calls[0]],
        )

    def test_failed_confirmation_discards_previously_confirmed_change(self):
        with self.assertRaisesRegex(
            withdrawals.WithdrawalError, "source_unavailable"
        ):
            self.check(["third"], [visibility.PRIVATE, visibility.UNKNOWN])
        self.assertEqual([], self.calls)

    def test_failed_listing_preserves_list_and_freshness(self):
        with (
            patch.object(visibility, "public_names", side_effect=OSError),
            self.assertRaisesRegex(
                withdrawals.WithdrawalError, "source_unavailable"
            ),
        ):
            watchdog.run({"root": "fixture"}, watchdog.CHECK)
        self.assertEqual([], self.calls)

    def test_change_limit_leaves_list_and_freshness_untouched(self):
        with patch.object(withdrawals, "ANOMALY_MINIMUM", 1):
            self.assertEqual("anomaly", self.check(["third"], [])["status"])
        self.assertEqual([], self.calls)

    def test_manual_withdrawal_survives_check_until_restored(self):
        config = {"root": "fixture"}
        self.assertEqual(
            "withdrawn",
            watchdog.run(config, watchdog.WITHDRAW, IDS[0])["status"],
        )
        self.assertNotIn(eligibility.CHECKED_AT, self.configmap["data"])
        self.assertEqual(
            1, self.check(CATALOG.values(), [])["eligibility"]["count"]
        )
        checked = self.configmap["data"][eligibility.CHECKED_AT]
        item = watchdog.run(config, watchdog.RESTORE, IDS[0])
        self.assertEqual("restored", item["status"])
        self.assertEqual(0, item["eligibility"]["count"])
        self.assertEqual(
            checked, self.configmap["data"][eligibility.CHECKED_AT]
        )

    def test_outdated_patch_cannot_replace_a_concurrent_update(self):
        earlier = {"metadata": self.configmap["metadata"].copy()}
        self.configmap["metadata"]["resourceVersion"] = "13"
        with self.assertRaises(subprocess.CalledProcessError):
            watchdog.publish(
                self.cluster, earlier, eligibility.EMPTY, {}, checked_at=123
            )
        self.assertNotIn(eligibility.CHECKED_AT, self.configmap["data"])

    def test_generation_keeps_the_live_eligibility_configmap(self):
        volumes = [
            {"name": "catalog-bundle", "persistentVolumeClaim": {}},
            {"name": "query-binding", "configMap": {"name": "old-binding"}},
            {"name": "query-credentials", "secret": {}},
            {
                "name": "eligibility",
                "configMap": {"name": "eligibility-fixture"},
            },
        ]
        template = {
            "metadata": {"labels": {}},
            "spec": {
                "containers": [{"env": [], "volumeMounts": []}],
                "volumes": volumes,
            },
        }
        cluster = SimpleNamespace(
            get=lambda *_: {
                "spec": {"selector": {"matchLabels": {}}, "template": template}
            },
            create=lambda *_args, **_kwargs: None,
            call=lambda *_args: None,
            probe=lambda *_args: None,
            target=lambda *_args: ("uid", "192.0.2.1"),
            key="fixture-key",
        )
        k3s_refresh.deploy(
            cluster,
            "new-catalog",
            {"slot": "seed"},
            {"slot": "new", "bundle_id": "fixture"},
            {},
            "fixture-password",
        )
        self.assertEqual(
            "eligibility-fixture", volumes[3]["configMap"]["name"]
        )
        self.assertEqual(
            "conversation-api-new", volumes[1]["configMap"]["name"]
        )
