"""A night that ends after any write continues from what was saved."""

import copy
import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from depositarai import eligibility, private_io
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.index_name import scoped_query_user
from depositarai.operations.catalog import transport
from depositarai.operations.deployment.refresh import (
    candidate as refresh_candidate,
)
from depositarai.operations.deployment.refresh import (
    cluster as refresh_cluster,
)
from depositarai.operations.deployment.refresh import export as refresh_export
from depositarai.operations.deployment.refresh import (
    preflight as refresh_preflight,
)
from depositarai.operations.deployment.refresh import (
    record,
    retirement,
)
from depositarai.operations.deployment.refresh import run as refresh
from depositarai.operations.metadata_sync import scan_pair
from depositarai.serialization import canonical_json
from tests.deployment.k3s.refresh.stand_in_site import (
    EXTENT_A,
    EXTENT_B,
    SERVICE_IP,
    RefreshFixture,
)


class NightlyCuts(RefreshFixture):
    """Reopen the files and the two remote stores after each write."""

    def setUp(self):
        super().setUp()
        self.objects = {}
        self.tracing = False

    def target(self, slot):
        self.assertEqual(1, self.replicas[slot])
        return slot, f"192.0.2.{list(self.manifests).index(slot) + 20}"

    def serving_slot(self, peer):
        if peer == SERVICE_IP:
            return self.routed
        return list(self.manifests)[int(peer.split(".")[-1]) - 20]

    def save_cut(self, step):
        folder = self.copies / str(len(self.cuts))
        shutil.copytree(self.root, folder)
        remote = copy.deepcopy(
            (
                self.routed,
                self.annotations,
                self.manifests,
                self.standbys,
                self.withdrawn,
                self.withdrawal_data,
                self.withdrawal_version,
                self.objects,
                self.indexes,
                self.users,
                self.patches,
            )
        )
        self.cuts.append((step, folder, remote))

    def reopen(self, folder, remote):
        self.root.rename(folder.with_suffix(".used"))
        shutil.copytree(folder, self.root)
        (
            self.routed,
            self.annotations,
            self.manifests,
            self.standbys,
            self.withdrawn,
            self.withdrawal_data,
            self.withdrawal_version,
            self.objects,
            self.indexes,
            self.users,
            self.patches,
        ) = remote
        self.cluster = refresh_cluster.Cluster(self.cfg, self.tick + 60)
        self.cluster.call = self.kube_call
        self.cluster.target = lambda row: self.target(row["slot"])
        self.cluster.endpoints = self.endpoints
        self.probes = []
        self.embedding_inputs = []
        self.bundle = CatalogBundle.load(
            Path(self.state()["active"]["bundle_path"]),
            expected_manifest_sha256=self.manifests[
                self.state()["active"]["slot"]
            ],
        )

    def create(self, kind, name, **fields):
        if kind == "Deployment":
            slot = fields["spec"]["selector"]["matchLabels"][record.SLOT]
            self.manifests[slot] = self.bundle.manifest_sha256
            self.standbys[name] = self.deployment(slot)
            self.standbys[name]["spec"] = fields["spec"]
        else:
            self.objects[kind.lower(), name] = fields
        self.save_cut(kind)

    def change_standby(self, verb, kind, deployment, *args):
        super().change_standby(verb, kind, deployment, *args)
        self.objects.pop((kind, deployment), None)
        if self.tracing:
            self.save_cut(f"{verb} {kind}")

    def trace_night(self):
        patch_route = self.patch_route

        def write(*args, **options):
            save(*args, **options)
            self.save_cut(args[1])

        def request(*args, **options):
            status, result = self.opensearch(*args, **options)
            if args[1] in {"PUT", "DELETE"} or args[2].endswith("/_bulk"):
                self.save_cut(f"{args[1]} {args[2]}")
            return status, result

        def switch(args):
            patch_route(args)
            self.save_cut("selector")

        def remove(path, *args, **options):
            unlink(path, *args, **options)
            if "dir_fd" in options and not str(path).startswith(".record-"):
                self.save_cut("unlink")

        def file_step(operation):
            def write(path, *args, **options):
                result = operation(path, *args, **options)
                if "dir_fd" in options or self.root in Path(path).parents:
                    self.save_cut(operation.__name__)
                return result

            return write

        save, unlink = private_io.write_file, os.unlink
        self.tracing = True
        with (
            patch.object(self, "patch_route", switch),
            patch.object(self.cluster, "create", self.create),
            patch.object(refresh_candidate, "deploy", self.deploy_candidate),
            patch.object(private_io, "write_file", write),
            patch.object(os, "unlink", remove),
            patch.object(os, "rmdir", file_step(os.rmdir)),
            patch.object(Path, "mkdir", file_step(Path.mkdir)),
            patch.object(Path, "rename", file_step(Path.rename)),
            patch.object(Path, "replace", file_step(Path.replace)),
            patch.object(transport.OpenSearchClient, "request", request),
        ):
            self.assertEqual(
                "refreshed",
                self.run_cli("--record-scheduled-result")[1]["status"],
            )
        self.tracing = False

    def check_page(self, release):
        slot = release["slot"]
        self.assertEqual(slot, self.routed)
        self.cluster.verify_route(release, self.state()["service_uid"])
        index = self.indexes[refresh_preflight.catalog_index_name(release)]
        spec = self.standbys[record.api_name(slot)]["spec"]
        name = refresh_cluster.withdrawal_list(spec)
        data = self.cluster.get("configmap", name)["data"]
        hidden = eligibility.parse(data[eligibility.FILE_NAME].encode()).ids
        self.assertIn(self.hidden, index.documents)
        self.assertNotIn(self.hidden, index.documents.keys() - hidden)
        self.assertIn(self.automatic, index.documents)
        self.assertIn(self.automatic, hidden)
        if refresh_export.offered(self.root).exists():
            downloaded = self.downloaded(during_write=True)
            self.assertNotIn(self.hidden, downloaded)
            self.assertNotIn(self.automatic, downloaded)

    def check_cut(self, old, serving, newest):
        state = self.state()
        self.check_page(newest if self.routed == newest["slot"] else serving)
        report = self.check_public()
        self.assertEqual(1, report["waiting_for_refresh"])
        self.assertEqual(
            "incomplete" if "pending" in state else "checked", report["status"]
        )
        self.assertIn(self.automatic, self.withdrawn)
        if "pending" in state:
            self.assertEqual(
                "rolled_back", refresh.run(self.cfg, rollback=True)["status"]
            )
            self.check_page(serving)
        state = self.state()
        previous = state.get("previous")
        if previous and not state.get("previous_unserved"):
            slot = previous["slot"]
            self.assertIn(record.api_name(slot), self.standbys)
            self.assertEqual(
                "restored", refresh.run(self.cfg, restore=True)["status"]
            )
            self.check_page(previous)
            return
        self.assertEqual(
            "no_previous_catalog",
            refresh.run(self.cfg, restore=True)["reason"],
        )
        self.assertEqual("refreshed", self.run_window(day=18)["status"])
        self.check_page(self.state()["active"])
        index = refresh_preflight.catalog_index_name(old)
        self.assertNotIn(index, self.indexes)
        self.assertFalse(self.users[scoped_query_user(index)].values)
        self.assertNotIn(old["slot"], self.replicas)
        self.assertFalse((self.root / old["slot"]).exists())
        self.assertFalse(self.objects)
        self.assertNotIn("retiring", self.state())

    def test_restart_after_each_write_of_a_changed_night(self):
        self.copies = Path(self.enterContext(TemporaryDirectory()))
        self.cuts = []
        self.hidden = self.rows[0]["id"]
        self.automatic = self.rows[1]["id"]
        self.time.time.side_effect = lambda: self.wall.timestamp()
        self.use_patch(scan_pair, "operator_time", self.time.time)
        self.withdrawn[self.automatic] = {
            "evidence": "private",
            "observed_at": "2026-12-15T18:00:00Z",
        }
        self.withdrawn[self.hidden] = {
            "evidence": "manual",
            "observed_at": "2026-12-15T18:00:00Z",
        }
        self.run_window()
        self.extent(EXTENT_A)
        self.set_window(day=16)
        self.run_cli("--record-scheduled-result")
        old, serving = self.state()["previous"], self.state()["active"]
        for kind in ("configmap", "secret"):
            self.objects[kind, record.api_name(old["slot"])] = {}
        # A second withdrawal falls between the two comparisons. The
        # newest catalog will have fresh text but the way back won't.
        self.withdrawn[self.automatic]["observed_at"] = "2026-12-16T21:00:00Z"
        self.rows[1]["notes"] = "New public description"
        self.extent(EXTENT_B)
        self.set_window(day=17)
        self.trace_night()
        newest = self.state()["active"]
        steps = {step for step, *_ in self.cuts}
        self.assertLessEqual(
            {
                "delete deployment",
                "selector",
                "Deployment",
                "Secret",
                "ConfigMap",
                record.STATE,
            },
            steps,
        )
        for number, (step, folder, remote) in enumerate(self.cuts):
            with self.subTest(number=number, step=step):
                self.reopen(folder, remote)
                self.check_cut(old, serving, newest)

    def test_deletion_resumes_even_on_a_duplicate_start(self):
        self.run_window()
        self.extent(EXTENT_A)
        self.run_window(day=16)
        old = self.state()["previous"]
        self.extent(EXTENT_B)
        real = self.cluster.call

        def lose_reply(verb, kind, *args, **options):
            result = real(verb, kind, *args, **options)
            if (verb, kind) == ("delete", "deployment"):
                raise TimeoutError
            return result

        with (
            patch.object(self.cluster, "call", lose_reply),
            self.assertRaises(TimeoutError),
        ):
            self.run_window(day=17)
        self.assertEqual(old, self.state()["retiring"])
        self.assertFalse(self.state().get("previous"))
        self.assertEqual("already_started", self.run_window(day=17)["reason"])
        self.assertNotIn("retiring", self.state())
        self.assertNotIn(
            refresh_preflight.catalog_index_name(old), self.indexes
        )

    def test_resuming_retirement_preserves_the_standby(self):
        self.run_window()
        self.extent(EXTENT_A)
        self.run_window(day=16)
        state = self.state()
        old = state.pop("previous")
        state["retiring"] = old
        state["previous"] = {**self.cfg["seed"], "slot": "seed"}
        (self.root / record.STATE).write_bytes(canonical_json(state))
        self.set_window(day=17)
        delete = retirement._delete

        def slow(*args):
            self.advance(125)
            return delete(*args)

        with patch.object(retirement, "_delete", slow):
            result = refresh.run(self.cfg)
        self.assertEqual("unchanged", result["status"])
        self.assertNotIn("retiring", self.state())
        self.assertEqual(state["previous"], self.state()["previous"])
        self.assertNotIn(
            refresh_preflight.catalog_index_name(old), self.indexes
        )

    def test_retirement_refuses_a_standby_slot_or_index(self):
        self.run_window()
        self.extent(EXTENT_A)
        self.run_window(day=16)
        state = self.state()
        old = state["previous"]
        for collision in (old, {**old, "slot": "e" * 16}):
            state["retiring"] = collision
            (self.root / record.STATE).write_bytes(canonical_json(state))
            with self.assertRaisesRegex(ValueError, "verification_failed"):
                self.run_window(day=17)
            self.assertEqual(state, self.state())
            self.assertIn(
                refresh_preflight.catalog_index_name(old), self.indexes
            )

    def test_retirement_cannot_delete_the_serving_or_first_slot(self):
        self.run_window()
        state = self.state()
        first = state.pop("previous")
        for target in (first, state["active"]):
            state["retiring"] = target
            (self.root / record.STATE).write_bytes(canonical_json(state))
            with self.assertRaises(ValueError):
                self.run_window(day=16)
            self.assertEqual(state, self.state())
            self.assertIn(self.routed, self.replicas)
            self.assertIn(self.seed.index, self.indexes)
