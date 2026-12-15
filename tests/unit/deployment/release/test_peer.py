"""Load the routed release from its own sealed records, without Docker IO."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
import copy
import dataclasses
from dataclasses import replace
import hashlib
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from search.operations.catalog import client_lease, execution
from search.operations.config import NativePublicEntry
from search.operations.deployment import composition, tls
from search.operations.deployment.gateway import bindings
from search.operations.deployment.images import build as image_build
from search.operations.deployment.release import peer as release_peer
from search.operations.deployment.runtime_docker import InferenceError
from search.operations.shared import private_io
from search.operations.state import locked_state
from tests.unit.deployment.release.compatibility_fixtures import (
    BASELINE,
    historical_module,
)
from tests.unit.deployment.release.test_host import routed_release
from tests.unit.deployment.test_composition import catalog, product


class Docker:
    def __init__(self, images):
        self.images = {image["Id"]: image for image in images}

    def inspect(self, reference):
        return copy.deepcopy(self.images[reference])


def write(parent_fd, path, value):
    """Write one canonical private record below an already open directory."""
    *directories, name = path.split("/")
    descriptors = []
    try:
        fd = parent_fd
        for directory in directories:
            create = directory not in private_io.os.listdir(fd)
            fd = private_io.open_child_directory(fd, directory, create=create)
            descriptors.append(fd)
        if name:
            private_io.write_json(
                fd,
                name,
                value,
                replace=name in private_io.os.listdir(fd),
                max_bytes=image_build.MAX_RECORD_BYTES,
            )
    finally:
        for fd in reversed(descriptors):
            private_io.os.close(fd)


class LoadPeerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="depositar-peer-")
        self.addCleanup(temporary.cleanup)
        self.config = replace(
            product(), state_root=Path(temporary.name) / "state"
        )
        with locked_state(self.config, create=True):
            pass
        self.peer, _rows, _networks = routed_release()
        peer = self.peer
        revision = peer.lease["revision"]
        self.identity = {
            "schema_version": 1,
            "revision": revision,
            "project": peer.project,
            "bundle_id": peer.lease["bundle_id"],
            "manifest_sha256": peer.lease["manifest_sha256"],
            "compose_sha256": execution.digest_record(peer.compose),
            "source_manifest_sha256": "3" * 64,
            "image_ids": {
                role: image["Id"] for role, image in peer.images.items()
            },
            "image_config_sha256": {
                role: execution.digest_record(image["Config"])
                for role, image in peer.images.items()
            },
            "active_changed": False,
        }
        self.complete = {
            **self.identity,
            "status": "private_release_running",
            **peer.release_proof,
        }
        self.route = b"server { listen 8080; }\n"
        self.prepared = {
            "status": "gateway_prepared",
            "gateway_image_proof": peer.gateway_image_proof,
        }
        self.activation = {
            "status": "gateway_active",
            "revision": revision,
            "release_project": peer.project,
            "prepared_sha256": execution.digest_record(self.prepared),
            "private_release_proof_sha256": execution.digest_record(
                peer.release_proof
            ),
            "route_sha256": hashlib.sha256(self.route).hexdigest(),
            "proof": peer.routed_proof,
        }
        self.docker = Docker([*peer.images.values(), peer.gateway_image])
        self.authority = {
            "source_manifest_sha256": "3" * 64,
            "images": {
                "conversation-api": peer.image_proof,
                "web": {
                    "source_sha256": peer.compose["services"]["web"]["labels"][
                        "io.depositar.ai.source.sha256"
                    ]
                },
            },
        }
        # B's renderer output for A's revision, before images and labels.
        self.plans = {
            "release": copy.deepcopy(peer.compose),
            "gateway": copy.deepcopy(peer.gateway_compose),
        }
        self.reader = mock.patch.object(
            release_peer.image_evidence,
            "read_completed_images_at_revision",
            side_effect=lambda *args: ({}, copy.deepcopy(self.authority)),
        ).start()
        self.addCleanup(mock.patch.stopall)
        self.seal()
        # B shares A's catalog but is another release.
        self.beside = {
            "project": "depositar-ai-release-" + "b" * 12 + "-" + "a" * 12,
            "bundle_id": self.identity["bundle_id"],
            "manifest_sha256": self.identity["manifest_sha256"],
        }

    def seal(self, *, pointer=None):
        slot = self.peer.project.removeprefix("depositar-ai-")
        records = {
            f"releases/{slot}/started.json": self.identity,
            f"releases/{slot}/compose.json": self.peer.compose,
            f"releases/{slot}/lease.json": self.peer.lease,
            f"releases/{slot}/complete.json": self.complete,
            "gateway/intent.json": {"status": "gateway_intent"},
            "gateway/compose.json": self.peer.gateway_compose,
            "gateway/prepared.json": self.prepared,
            "gateway/routes/": None,
            "gateway/activation/complete.json": self.activation,
        }
        with locked_state(self.config) as store:
            for path, value in records.items():
                write(store.fd, path, value)
            routes = private_io.open_child_directory(store.fd, "gateway")
            try:
                child = private_io.open_child_directory(routes, "routes")
                try:
                    private_io.write_file(
                        child,
                        "active.conf",
                        self.route,
                        replace="active.conf" in private_io.os.listdir(child),
                        max_bytes=16384,
                    )
                finally:
                    private_io.os.close(child)
            finally:
                private_io.os.close(routes)
            store.write(
                "active.json",
                pointer
                or {
                    "schema_version": 1,
                    "status": "gateway_active",
                    "revision": self.identity["revision"],
                    "project": composition.GATEWAY_PROJECT,
                    "release_project": self.peer.project,
                    "bundle_id": self.identity["bundle_id"],
                    "manifest_sha256": self.identity["manifest_sha256"],
                    "activation_complete_sha256": execution.digest_record(
                        self.activation
                    ),
                    "active_changed": True,
                },
                replace=True,
            )

    def load(self, identity=None, *, catalogs=None, loader=release_peer):
        with locked_state(self.config) as store:
            pointer = release_peer.read_pointer(store)
            return loader.load(
                self.config,
                store,
                self.docker,
                pointer,
                identity=identity or self.beside,
                source_plan={"revision": "fixture"},
                render=lambda revision, plan=None: copy.deepcopy(self.plans),
                catalogs=catalogs,
            )

    def reject(self, code):
        with self.assertRaisesRegex(
            release_peer.PeerError, "^release_peer_" + code + "$"
        ):
            self.load()

    def test_sealed_records_reproduce_the_routed_release(self):
        loaded = self.load()
        self.assertEqual(
            dataclasses.replace(loaded, pointer={}),
            self.peer,
        )
        self.assertEqual(loaded.pointer["release_project"], self.peer.project)
        self.assertEqual(
            self.reader.call_args.args[3], self.identity["revision"]
        )

    def test_current_renderer_can_verify_a_release_without_the_notice_mount(
        self,
    ):
        legacy = copy.deepcopy(self.peer.compose)
        legacy["x-depositar-plan"].pop("site_notice")
        volumes = legacy["services"]["web"]["volumes"]
        notice = next(
            mount for mount in volumes if mount["target"] == "/site-notice"
        )
        volumes.remove(notice)
        config = replace(self.config, state_root=Path(notice["source"]).parent)
        release_peer._require_profile(
            config,
            replace(self.peer, compose=legacy),
            self.plans,
            self.authority,
            self.complete,
        )

    def test_current_renderer_recognises_legacy_release_and_gateway(self):
        for driver, options in (
            ("json-file", {"max-size": "5m", "max-file": "3"}),
            ("journald", {"tag": "{{.Name}}"}),
        ):
            peer = copy.deepcopy(self.peer)
            for compose in (peer.compose, peer.gateway_compose):
                for service in compose["services"].values():
                    service["logging"] = {"driver": driver, "options": options}
            args = (
                self.config,
                peer,
                self.plans,
                self.authority,
                self.complete,
            )
            release_peer._require_profile(*args)
            peer.gateway_compose["services"]["web-nginx"]["pids_limit"] += 1
            with self.assertRaisesRegex(ValueError, "profile_incompatible"):
                release_peer._require_profile(*args)

    def test_no_peer_without_pointer_or_when_b_is_the_routed_release(self):
        self.assertIsNone(
            self.load({**self.beside, "project": self.peer.project})
        )
        with locked_state(self.config) as store:
            private_io.os.unlink("active.json", dir_fd=store.fd)
            self.assertIsNone(release_peer.read_pointer(store))

    def test_unknown_pointer_shape_is_refused(self):
        with locked_state(self.config) as store:
            pointer = store.read("active.json")
        for change in ({"schema_version": 2}, {"epoch": 1}):
            with self.subTest(change=change):
                self.seal(pointer={**pointer, **change})
                self.reject("pointer_unsupported")

    def test_another_catalog_is_refused(self):
        self.beside["bundle_id"] = "f" * 64
        self.reject("catalog_not_shared")

    def test_another_catalog_loads_with_the_peer_catalog_loader(self):
        """B on a new slot loads A's own catalog from A's lease."""
        self.beside["bundle_id"] = "f" * 64
        plan = {"project": self.peer.lease["catalog_project"]}
        catalog = SimpleNamespace(context={"plan": plan})
        leases = []

        def catalogs(lease):
            leases.append(lease)
            return catalog

        loaded = self.load(catalogs=catalogs)
        self.assertIs(loaded.catalog, catalog)
        self.assertEqual(leases, [self.peer.lease])
        # A shared catalog keeps the loader's None.
        self.assertIsNone(self.load(catalogs=lambda lease: None).catalog)

    def test_a_peer_catalog_is_rendered_with_its_own_plan(self):
        self.beside["bundle_id"] = "f" * 64
        plan = {"project": "own"}
        calls = []

        def render(revision, plan=None):
            calls.append((revision, plan))
            return copy.deepcopy(self.plans)

        with locked_state(self.config) as store:
            release_peer.load(
                self.config,
                store,
                self.docker,
                release_peer.read_pointer(store),
                identity=self.beside,
                source_plan={"revision": "fixture"},
                render=render,
                catalogs=lambda lease: SimpleNamespace(context={"plan": plan}),
            )
        self.assertEqual(calls, [(self.identity["revision"], plan)])

    def test_changed_records_are_refused(self):
        changes = {
            "prepared": lambda: self.prepared.update(status="changed"),
            "activation": lambda: self.activation.update(status="changed"),
            "activation_digest": lambda: self.activation.update(extra=True),
            "compose": lambda: self.complete.update(compose_sha256="0" * 64),
            "started": lambda: self.identity.update(active_changed=True),
            "release_proof": lambda: self.complete.update(
                start_identity_sha256="0" * 64
            ),
            "gateway_compose": lambda: self.peer.gateway_compose.update(
                name="changed"
            ),
            "lease": lambda: self.peer.lease.update(phase="changed"),
            "route": lambda: setattr(self, "route", b"changed\n"),
        }
        for kind, change in changes.items():
            with self.subTest(kind=kind):
                self.setUp()
                with locked_state(self.config) as store:
                    pointer = store.read("active.json")
                change()
                # The pointer stays bound to the original activation.
                self.seal(pointer=pointer)
                self.reject("records_invalid")

    def test_another_rendering_profile_is_refused_before_runtime(self):
        """B's rules would misread A when the two revisions render apart."""
        for plan, change in (
            (
                "release",
                lambda c: c["services"]["web"]["environment"].update(
                    NEW_SETTING="1"
                ),
            ),
            (
                "gateway",
                lambda c: c["services"]["web-nginx"].update(
                    stop_grace_period="30s"
                ),
            ),
        ):
            with self.subTest(plan=plan):
                self.setUp()
                change(self.plans[plan])
                self.reject("profile_incompatible")

    def use_native_plans(self, renderer):
        plan = catalog(self.config)
        plans = renderer.render_composition(
            self.config,
            plan,
            renderer.QueryBindingPaths.for_catalog(self.config, plan),
            self.identity["revision"],
            uid=21599,
            gid=564,
            inference_source_sha256="6" * 64,
        )
        for name, original in (
            ("release", self.peer.compose),
            ("gateway", self.peer.gateway_compose),
        ):
            for role, service in plans[name]["services"].items():
                for field in ("image", "labels"):
                    if field in original["services"][role]:
                        service[field] = original["services"][role][field]
        return plans

    def seal_native_peer(self, plans):
        self.identity.update(
            project=plans["release"]["name"],
            compose_sha256=execution.digest_record(plans["release"]),
        )
        self.complete.update(self.identity)
        proof = {
            **self.peer.routed_proof,
            "gateway_compose_sha256": execution.digest_record(
                plans["gateway"]
            ),
        }
        self.activation.update(
            revision=self.identity["revision"],
            release_project=self.identity["project"],
            proof=proof,
        )
        self.peer = replace(
            self.peer,
            compose=plans["release"],
            gateway_compose=plans["gateway"],
            routed_proof=proof,
        )
        self.seal()

    def test_peer_loads_the_historical_native_archive(self):
        historical = historical_module(
            "search/operations/deployment/composition.py"
        )
        entry = NativePublicEntry(
            self.config.state_root / "entry.json",
            "192.168.50.0/29",
            "https://public.example.test",
            self.config.state_root / "edge-key",
            self.config.state_root / "tls",
            "10.240.10.0/29",
        )
        self.config = replace(self.config, native_public_entry=entry)
        self.identity["revision"] = BASELINE
        with mock.patch.object(tls, "certificate_serial", return_value="A1"):
            current = self.use_native_plans(composition)
            # The historical renderer imports its model pins at render time.
            from search.operations.catalog.reuse import (
                LEGACY_MANIFEST,
                LEGACY_MODEL,
            )

            with (
                mock.patch("search.catalog.embedding.MODEL", LEGACY_MODEL),
                mock.patch(
                    "search.catalog.embedding.MODEL_DIGEST", LEGACY_MANIFEST
                ),
            ):
                self.seal_native_peer(self.use_native_plans(historical))
            # A new inference recipe requires a cutover. The two releases
            # can only overlap when they share the same inference networks.
            self.plans = current
            self.reject("profile_incompatible")
            with mock.patch.object(
                composition, "_inference", historical._inference
            ):
                self.plans = self.use_native_plans(composition)
        self.assertEqual(self.peer.compose, self.load().compose)
        self.plans = current
        self.seal_native_peer(self.use_native_plans_with_receipt())
        historical_peer = historical_module(
            "search/operations/deployment/release/peer.py"
        )
        self.assertEqual(
            self.peer.compose, self.load(loader=historical_peer).compose
        )

    def use_native_plans_with_receipt(self):
        self.identity.update(bindings.public_entry_receipt(self.config))
        with mock.patch.object(tls, "certificate_serial", return_value="A1"):
            return self.use_native_plans(composition)

    def test_changed_or_unverified_images_are_refused(self):
        image = self.docker.images[self.peer.images["web"]["Id"]]
        image["Config"]["Env"].append("CHANGED=1")
        self.reject("image_changed")
        image["Config"]["Env"].pop()
        self.reader.side_effect = InferenceError("inference_fixture")
        self.reject("images_unverified")
        self.reader.side_effect = lambda *args: (
            {},
            {**self.authority, "source_manifest_sha256": "0" * 64},
        )
        self.reject("images_unverified")
        self.reader.side_effect = InferenceError(
            "inference_origin_reranker_source_changed"
        )
        self.reject("inference_not_shared")

    def load_recorded(self, routed=None, **changes):
        """Load A as a switch recovery does, from its binding records."""
        prepared = {
            **self.prepared,
            "release_project": self.peer.project,
            "release_complete_sha256": execution.digest_record(self.complete),
            **changes,
        }
        with locked_state(self.config) as store:
            return release_peer.load_recorded(
                self.config,
                store,
                self.docker,
                {
                    "release_project": self.peer.project,
                    "revision": self.identity["revision"],
                },
                (self.peer.gateway_compose, prepared),
                routed,
                identity=self.beside,
                source_plan={"revision": "fixture"},
                render=lambda revision: copy.deepcopy(self.plans),
            )

    def test_recorded_release_matches_the_pointer_loader(self):
        """A recovery reads A without its pointer or activation records."""
        routed = self.load_recorded(copy.deepcopy(self.peer.routed_proof))
        self.assertEqual(
            dataclasses.replace(self.load(), pointer={}),
            dataclasses.replace(routed, pointer={}),
        )
        standby = self.load_recorded()
        self.assertEqual(
            dataclasses.replace(
                self.peer,
                pointer={},
                gateway_id=None,
                ingress_id=None,
                routed_proof=None,
                routed=False,
            ),
            dataclasses.replace(standby, pointer={}),
        )

    def test_recorded_release_must_be_bound_to_its_records(self):
        changed_proof = {
            **self.peer.routed_proof,
            "release_proof_sha256": "0" * 64,
        }
        for name, load in (
            (
                "this release",
                lambda: self.load_recorded(release_project="other"),
            ),
            (
                "completion",
                lambda: self.load_recorded(release_complete_sha256="0" * 64),
            ),
            ("routed proof", lambda: self.load_recorded(changed_proof)),
        ):
            with self.subTest(name=name):
                with self.assertRaisesRegex(
                    release_peer.PeerError, "^release_peer_records_invalid$"
                ):
                    load()
        self.beside["project"] = self.peer.project
        with self.assertRaisesRegex(
            release_peer.PeerError, "^release_peer_records_invalid$"
        ):
            self.load_recorded()

    def test_member_names_the_shared_catalog(self):
        identity = {
            key: self.peer.lease[key] for key in client_lease.CATALOG_FIELDS
        }
        own = self.peer.catalog_identity(identity)
        self.assertEqual(
            own["catalog_revision"], self.peer.lease["catalog_revision"]
        )
        with self.assertRaisesRegex(
            release_peer.PeerError, "^release_peer_catalog_not_shared$"
        ):
            self.peer.catalog_identity({**identity, "physical_index": "other"})


class PeerCatalogLoaderTests(unittest.TestCase):
    """A's own catalog slot, read from its sealed plan."""

    SLOT = "b" * 12 + "-" + "7" * 12

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="depositar-peer-")
        self.addCleanup(temporary.cleanup)
        self.config = replace(
            product(), state_root=Path(temporary.name) / "state"
        )
        with locked_state(self.config, create=True) as store:
            write(store.fd, f"catalogs/{self.SLOT}/plan.json", self.plan())
        self.own = {
            "plan": {
                "project": "depositar-ai-catalog-" + "b" * 12 + "-" + "a" * 12
            },
            "repo": Path("/srv/checkout"),
            "runner": object(),
        }
        self.lease = {
            "catalog_project": "depositar-ai-catalog-" + self.SLOT,
            "bundle_id": "b" * 64,
            "manifest_sha256": "c" * 64,
        }
        self.locks, self.loaded = [], []
        self.authority = {"catalog_identity": {"fixture": 1}}
        self.images = {"fess-search": {"image_id": "sha256:" + "1" * 64}}

        def load_context(config, plan, *, repo_root, runner):
            self.loaded.append((plan, repo_root, runner))
            return {
                "plan": plan,
                "bundle": SimpleNamespace(bundle_id=plan["bundle_id"]),
            }

        @contextmanager
        def lock(context):
            self.locks.append("held")
            yield
            self.locks.append("released")

        for target, name, value in (
            (release_peer.execution, "load_context", load_context),
            (release_peer.execution, "operation_lock", lock),
            (
                release_peer.query,
                "read_authority",
                lambda context: copy.deepcopy(self.authority),
            ),
            (
                release_peer.execution,
                "load_images",
                lambda context: copy.deepcopy(self.images),
            ),
        ):
            mock.patch.object(target, name, value).start()
        self.addCleanup(mock.patch.stopall)
        self.docker = Docker([{"Id": "sha256:" + "1" * 64, "Config": {}}])

    def plan(self, **changes):
        return {
            "project": "depositar-ai-catalog-" + self.SLOT,
            "bundle_id": "b" * 64,
            "manifest_sha256": "c" * 64,
            **changes,
        }

    def load(self, lease=None):
        with ExitStack() as stack:
            loader = release_peer.catalogs(
                self.config, stack, self.docker, self.own
            )
            return loader(lease or self.lease)

    def test_own_slot_needs_no_second_catalog(self):
        self.assertIsNone(
            self.load(
                {**self.lease, "catalog_project": self.own["plan"]["project"]}
            )
        )
        self.assertEqual(self.loaded, [])

    def test_another_slot_is_verified_locked_and_rechecked(self):
        with ExitStack() as stack:
            catalog = release_peer.catalogs(
                self.config, stack, self.docker, self.own
            )(self.lease)
            self.assertEqual(self.locks, ["held"])
            self.assertEqual(catalog.project, self.lease["catalog_project"])
            self.assertEqual(
                catalog.network,
                self.lease["catalog_project"] + "_search_backend",
            )
            self.assertEqual(catalog.authority, self.authority)
            self.assertEqual(
                catalog.inspections["fess-search"]["Id"], "sha256:" + "1" * 64
            )
            # The slot is verified with this checkout and runner.
            plan, repo, runner = self.loaded[0]
            self.assertEqual(plan, self.plan())
            self.assertEqual(
                (repo, runner), (self.own["repo"], self.own["runner"])
            )
            catalog.recheck()
            self.authority["catalog_identity"]["fixture"] = 2
            with self.assertRaisesRegex(
                release_peer.PeerError, "^release_peer_catalog_changed$"
            ):
                catalog.recheck()
        self.assertEqual(self.locks, ["held", "released"])

    def test_a_slot_that_does_not_match_the_lease_is_unverified(self):
        cases = {
            "bundle": {**self.lease, "bundle_id": "f" * 64},
            "manifest": {**self.lease, "manifest_sha256": "f" * 64},
            "name": {
                **self.lease,
                "catalog_project": "depositar-ai-catalog-x",
            },
            "missing": {
                **self.lease,
                "catalog_project": "depositar-ai-catalog-"
                + "c" * 12
                + "-"
                + "7" * 12,
            },
        }
        for kind, lease in cases.items():
            with self.subTest(kind=kind):
                with self.assertRaisesRegex(
                    release_peer.PeerError, "^release_peer_catalog_unverified$"
                ):
                    self.load(lease)
        self.assertNotIn("held", self.locks)

    def test_a_slot_this_checkout_cannot_verify_is_unverified(self):
        def refuse(*args, **kwargs):
            raise release_peer.execution.RuntimeError("catalog_fixture")

        with mock.patch.object(release_peer.execution, "load_context", refuse):
            with self.assertRaisesRegex(
                release_peer.PeerError, "^release_peer_catalog_unverified$"
            ):
                self.load()


if __name__ == "__main__":
    unittest.main()
