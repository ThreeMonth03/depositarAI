"""Exercise the nine offline forward-rotation fixture groups."""

from contextlib import ExitStack
from copy import deepcopy
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from search.operations.catalog.execution import digest_record
from search.operations.deployment.gateway import runtime, switch
from search.operations.deployment.provider import adoption
from search.operations.deployment.release import controller
from search.operations.deployment.release import runtime as release_runtime
from search.operations.shared.private_io import canonical
from search.operations.state import locked_state
from tests.unit.catalog import test_runtime as catalog
from tests.unit.deployment import (
    test_cutover,
    test_edge_tls,
    test_inference_runtime,
    test_session_store,
)
from tests.unit.deployment.gateway import test_preparation, test_runtime
from tests.unit.deployment.public_entry import test_updates

OLD = {"driver": "json-file", "options": {"max-size": "5m", "max-file": "3"}}
INSPECT = {"Type": "json-file", "Config": {"max-size": "5m", "max-file": "3"}}


def seal(path, **records):
    for name, value in records.items():
        (path / (name + ".json")).write_bytes(canonical(value))


class PredecessorRotationTests(unittest.TestCase):
    def _preparation_fixture(self):
        case = test_preparation.GatewayPreparationTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        return case

    def _routed_gateway(self):
        values = test_runtime.evidence()
        gateway = values["gateway_compose"]
        service = gateway["services"]["web-nginx"]
        service["logging"] = OLD
        row = values["containers"][-1]["HostConfig"]
        row["LogConfig"] = INSPECT
        proof = values["gateway_image_proof"]
        stamp = {"source_manifest_sha256": "a" * 64}
        inputs = SimpleNamespace(
            compose=values["compose"],
            lease=values["lease"],
            preparation={"compose.json": gateway},
            prepared={**stamp, "gateway_image_proof": proof},
        )
        auth = SimpleNamespace(
            images={**stamp, "images": {"web-nginx": proof}}
        )
        runtime.validate_runtime(**values)
        switch._Switch._gateway_plan(inputs, auth)
        with self.assertRaisesRegex(ValueError, "service_plan_invalid"):
            runtime._plan(gateway, inputs.compose, inputs.lease, proof)
        row["PidsLimit"] = 33
        with self.assertRaises(ValueError):
            runtime.validate_runtime(**values)
        service["pids_limit"] = 33
        with self.assertRaisesRegex(ValueError, "service_plan_invalid"):
            switch._Switch._gateway_plan(inputs, auth)

    def _prepared_gateway(self):
        case = self._preparation_fixture()
        case.route_another_release()
        case.prepare()
        root = case.config.state_root / "gateway-standby"
        records = {
            name: json.loads((root / f"{name}.json").read_bytes())
            for name in ("compose", "intent", "prepared")
        }
        compose = records["compose"]
        service = compose["services"]["web-nginx"]
        service["logging"] = OLD

        def read():
            digest = digest_record(compose)
            for name in ("intent", "prepared"):
                records[name]["compose_sha256"] = digest
            seal(root, **records)
            self.assertEqual(case.read_prepared()["compose_sha256"], digest)

        read()
        service["pids_limit"] += 1
        with self.assertRaisesRegex(ValueError, "gateway_evidence_changed"):
            read()

    def _provider_adoption(self):
        case = self._preparation_fixture()
        rendered = case.compose
        historical = deepcopy(rendered)
        for service in historical["services"].values():
            service["logging"] = OLD
        with locked_state(case.config) as store, ExitStack() as stack:

            def read():
                started = {"revision": case.revision}
                started["compose_sha256"] = digest_record(historical)
                complete = {**case.completed, **started}
                seal(
                    case.slot,
                    compose=historical,
                    started=started,
                    complete=complete,
                )
                store.write("release-candidate.json", complete, replace=True)
                inputs = SimpleNamespace(
                    host=SimpleNamespace(compose=rendered),
                    identity=dict(
                        started, compose_sha256=digest_record(rendered)
                    ),
                )
                with patch.object(
                    controller, "_runtime_inputs", return_value=inputs
                ):
                    state = adoption._native_inputs(
                        stack,
                        case.config,
                        store,
                        case.plan,
                        case.repo,
                        case.revision,
                        {},
                    )
                state.final_records()

            read()
            historical["services"]["web"]["pids_limit"] += 1
            with self.assertRaisesRegex(
                ValueError, "release_authority_changed"
            ):
                read()

    def _routed_release(self):
        values = test_runtime.release_evidence()
        compose = values["compose"]
        for row in values["containers"]:
            role = row["Config"]["Labels"]["com.docker.compose.service"]
            compose["services"][role]["logging"] = OLD
            row["HostConfig"]["LogConfig"] = INSPECT
        values["lease"]["release_compose_sha256"] = digest_record(compose)
        release_runtime.validate_runtime(**values)
        values["containers"][0]["HostConfig"]["PidsLimit"] = 1
        with self.assertRaises(ValueError):
            release_runtime.validate_runtime(**values)

    def test_forward_rotation_fixture_groups(self):
        cases = (
            test_session_store.SessionStoreTests(
                "test_offline_logging_migration_preserves_aof_and_password"
            ),
            catalog.CatalogCoreProfileTests(
                "test_catalog_predecessor_runtime_matches_sealed_logging"
            ),
            test_inference_runtime.InferenceRuntimeTests(
                "test_reused_inference_seal_binds_historical_policy_and_digest"
            ),
            test_updates.PublicEntryUpdatesTests(
                "test_native_migration_explicitly_reuses_retired_state"
            ),
        )
        for action in (
            self._routed_gateway,
            self._prepared_gateway,
            self._provider_adoption,
            self._routed_release,
        ):
            with self.subTest(group=action.__name__):
                action()
        for case in cases:
            with self.subTest(group=case.id()):
                result = case.run()
                self.assertTrue(
                    result.wasSuccessful(), result.errors + result.failures
                )
        with self.subTest(group="office"):
            vm, origin = (
                test_cutover.VmDowntimeTests,
                test_edge_tls.EdgeOriginTests,
            )
            vm("test_legacy_listener_can_be_retained_or_replaced").debug()
            origin("test_cross_state_origin_handoff_and_rollback").debug()
