"""Real three-plane policy integration under the release host, without Docker
IO.
"""

from __future__ import annotations

import copy
import json
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from search.operations.catalog import client_lease, policy
from search.operations.deployment import (
    composition,
    inference_runtime,
    session_store,
)
from search.operations.deployment.gateway import runtime as gateway_runtime
from search.operations.deployment.gpu.contract import TraceBindProof
from search.operations.deployment.release import controller as release
from search.operations.deployment.release import peer as release_peer
from tests.unit.catalog.test_client_lease import (
    REVISION,
)
from tests.unit.catalog.test_client_lease import (
    leased_runtime_evidence as catalog_evidence,
)
from tests.unit.deployment.catalog_fixtures import sealed_catalog_storage
from tests.unit.deployment.gateway.test_runtime import (
    evidence as gateway_evidence,
)
from tests.unit.deployment.release.test_runtime import (
    evidence as release_evidence,
)
from tests.unit.deployment.test_composition import product
from tests.unit.deployment.test_inference_runtime import images, snapshot
from tests.unit.deployment.test_session_store import (
    IDENTITY as SESSION_IDENTITY,
)
from tests.unit.deployment.test_session_store import (
    snapshot as redis_snapshot,
)

pytestmark = [pytest.mark.integration, pytest.mark.host_runtime]

PEER_API, PEER_CPU = "d" * 64, ("de" * 32, "ad" * 32)
PEER_WEBSITE, GATEWAY, INGRESS = "a" * 64, "9a" * 32, "b" * 64
# Release A's own catalog slot when it differs from B's.
OWN_REVISION, OWN_NETWORK = "7" * 40, "71" * 32
OWN_CORES = {"fess-search": "72" * 32, "opensearch-search": "73" * 32}
OWN_EMBEDDING = "74" * 32


def remap_inference_ids(containers, networks, network_ids):
    """Rewrite synthetic inference container and network rows in place."""
    replaced_ids = {}
    for row, character in zip(containers, "abc"):
        replaced_ids[row["Id"]] = character * 64
        row["Id"] = character * 64
    for network in networks:
        network["Id"] = network_ids[network["Name"]]
        network["Containers"] = {
            replaced_ids[identifier]: member
            for identifier, member in network["Containers"].items()
        }
    for row in containers:
        for name, attachment in row["NetworkSettings"]["Networks"].items():
            attachment["NetworkID"] = network_ids[name]


def add_sessions(compose, groups, networks):
    webs = [
        row
        for group in groups.values()
        for row in group
        if row["Config"]["Labels"].get("com.docker.compose.service") == "web"
    ]
    project = session_store.release_project(compose)
    rows, network = redis_snapshot(
        session_store.root_for(compose), webs, project=project
    )
    groups[project] = rows
    networks[network["Name"]] = network


def evidence(test, **release_options):
    """Align existing catalog, GPU and website fixtures to one actual topology.

    These are Docker inspection fixtures, not self-authenticating host
    receipts. The callback below represents the separately sealed inference
    receipt while every actual container/network profile is checked by the
    real validators.
    """
    cpu = release_evidence(**release_options)
    catalog = catalog_evidence()
    catalog_project = catalog["core_plan"]["project"]
    cpu_compose = cpu["compose"]
    gpu_compose = composition._inference(
        product(), REVISION, 21599, 564, inference_source_sha256="6" * 64
    )
    gpu_images = images()
    # All Ollama roles share one immutable image/config in a real daemon.
    ollama = copy.deepcopy(cpu["images"]["filtered-embedding"])
    gpu_images.update({"scope-model": ollama, "answer-model": ollama})
    gpu_images["reranker"]["Id"] = "sha256:" + "c" * 64
    for role, image in gpu_images.items():
        gpu_compose["services"][role]["image"] = image["Id"]
    gpu_containers, gpu_networks = snapshot(gpu_compose, gpu_images)
    remap_inference_ids(
        gpu_containers, gpu_networks, cpu["lease"]["network_ids"]
    )
    catalog_containers = catalog["core_containers"]
    for row in catalog_containers:
        if (
            row["Config"]["Labels"]["com.docker.compose.service"]
            == "ollama-embedding"
        ):
            row["Id"] = "6" * 64
    catalog_network = catalog["catalog_network"]
    website_network = cpu["networks"][0]
    leased = (
        {
            catalog_project: catalog_containers,
            gpu_compose["name"]: gpu_containers,
            cpu_compose["name"]: cpu["containers"],
        },
        {
            network["Name"]: network
            for network in [catalog_network, *gpu_networks, website_network]
        },
    )
    api_id = cpu["lease"]["api_container_id"]
    for network in gpu_networks:
        network["Containers"][api_id] = {"Name": "not-authority"}
    baseline = copy.deepcopy(leased)
    baseline[0].pop(cpu_compose["name"])
    baseline[1].pop(website_network["Name"])
    for network in baseline[1].values():
        network["Containers"].pop(api_id, None)
    context = {
        "plan": catalog["core_plan"],
        "compose": catalog["core_compose"],
        "bundle": SimpleNamespace(bundle_id=cpu["lease"]["bundle_id"]),
    }
    sealed_catalog_storage(test, context)
    catalog_proof = policy.validate_runtime(
        context["plan"],
        context["compose"],
        catalog["core_images"],
        baseline[0][catalog_project],
        baseline[1][catalog_network["Name"]],
    )
    gpu_proof = inference_runtime.validate_runtime(
        gpu_compose,
        gpu_images,
        baseline[0][gpu_compose["name"]],
        [baseline[1][network["Name"]] for network in gpu_networks],
    )
    authority = {
        "catalog_identity": cpu["catalog_identity"],
        "runtime": catalog_proof,
    }
    verified = []

    def verify_inference(proof):
        release._same(
            {key: proof[key] for key in release.PROOF_FIELDS},
            gpu_proof,
            "release_inference_receipt_changed",
        )
        verified.append(copy.deepcopy(proof))

    host = release._Host(
        None,
        context,
        authority,
        catalog["core_images"],
        catalog["core_image_inspections"],
        gpu_compose,
        gpu_images,
        verify_inference,
        cpu_compose,
        cpu["images"],
        cpu["image_proof"],
    )
    test.enterContext(
        mock.patch.object(
            session_store, "recorded", return_value=SESSION_IDENTITY
        )
    )
    add_sessions(cpu_compose, *leased)
    return host, baseline, leased, cpu["lease"], verified


def routed_release(*, catalog_network=None):
    """Release A and its gateway, with the proof its activation recorded.

    With ``catalog_network`` A's lease names its own catalog slot, whose
    network snapshot this is.
    """
    values = release_evidence(
        revision="6" * 40,
        api_id=PEER_API,
        image_id="sha256:" + "f" * 64,
        cpu_ids=PEER_CPU,
        **(
            {}
            if catalog_network is None
            else {"catalog_revision": OWN_REVISION}
        ),
    )
    website = values["compose"]["networks"]["website"]["name"]
    values["lease"]["network_ids"][website] = PEER_WEBSITE
    values["networks"][0]["Id"] = PEER_WEBSITE
    for row in values["containers"]:
        row["NetworkSettings"]["Networks"][website]["NetworkID"] = PEER_WEBSITE
    if catalog_network is not None:
        _own_catalog_ids(values, catalog_network)
    routed = gateway_evidence(values, gateway_id=GATEWAY, ingress_id=INGRESS)
    peer = release_peer.Peer(
        pointer={},
        compose=routed["compose"],
        images=routed["images"],
        lease=routed["lease"],
        image_proof=routed["image_proof"],
        gateway_compose=routed["gateway_compose"],
        gateway_image=routed["gateway_image"],
        gateway_image_proof=routed["gateway_image_proof"],
        gateway_id=GATEWAY,
        ingress_id=INGRESS,
        release_proof=routed["release_proof"],
        routed_proof=gateway_runtime.validate_runtime(**routed),
    )
    return peer, routed["containers"], routed["networks"]


def peer_evidence(test):
    """The host topology with routed release A running beside B's slot."""
    host, baseline, leased, lease, verified = evidence(test)
    peer, rows, networks = routed_release()
    host.peer = peer
    shared = [
        host.context["plan"]["project"] + "_search_backend",
        *(
            item["name"]
            for item in host.inference_compose["networks"].values()
        ),
    ]
    for groups, named in (baseline, leased):
        groups[peer.project] = copy.deepcopy(rows)
        for network in networks:
            named[network["Name"]] = copy.deepcopy(network)
        for name in shared:
            named[name]["Containers"][PEER_API] = {"Name": "not-authority"}
        add_sessions(host.compose, groups, named)
    return host, baseline, leased, lease, verified


def standby_evidence(test):
    """Release A beside the routed release after a switch: A's gateway is
    gone and A keeps only its release proof."""
    host, baseline, leased, lease, verified = peer_evidence(test)
    host.peer = host.peer.unrouted()
    ingress = composition.GATEWAY_PROJECT + "_ingress"
    for groups, named in (baseline, leased):
        groups[host.peer.project] = [
            row for row in groups[host.peer.project] if row["Id"] != GATEWAY
        ]
        named.pop(ingress, None)
        for network in named.values():
            network["Containers"].pop(GATEWAY, None)
    return host, baseline, leased, lease, verified


def _own_catalog_ids(values, network):
    """Point A's lease and API at its own catalog's network and cores."""
    lease = values["lease"]
    name = lease["catalog_project"] + "_search_backend"
    for record in (lease, values["catalog_identity"]):
        record["catalog_network_id"] = OWN_NETWORK
        record["core_container_ids"] = dict(OWN_CORES)
    lease["network_ids"][name] = OWN_NETWORK
    for row in values["containers"]:
        attachment = row["NetworkSettings"]["Networks"].get(name)
        if attachment is not None:
            attachment["NetworkID"] = OWN_NETWORK
    values["catalog_network"] = network


def own_catalog(test):
    """Catalog slot C1 with its own IDs, and the baseline its query
    authority sealed."""
    core = catalog_evidence(catalog_revision=OWN_REVISION)
    project = core["core_plan"]["project"]
    ids = {**OWN_CORES, "ollama-embedding": OWN_EMBEDDING}
    for row in core["core_containers"]:
        role = row["Config"]["Labels"]["com.docker.compose.service"]
        row["Id"] = ids[role]
        if role in OWN_CORES:
            row["NetworkSettings"]["Networks"][project + "_search_backend"][
                "NetworkID"
            ] = OWN_NETWORK
        else:
            row["HostConfig"]["NetworkMode"] = (
                "container:" + OWN_CORES["fess-search"]
            )
    network = core["catalog_network"]
    network["Id"] = OWN_NETWORK
    network["Containers"] = {
        identifier: {} for identifier in OWN_CORES.values()
    }
    context = {
        "plan": core["core_plan"],
        "compose": core["core_compose"],
        "bundle": SimpleNamespace(bundle_id=core["lease"]["bundle_id"]),
    }
    sealed_catalog_storage(test, context)
    runtime = policy.validate_runtime(
        context["plan"],
        context["compose"],
        core["core_images"],
        core["core_containers"],
        network,
    )
    return core, context, runtime, network


def separate_evidence(test):
    """Routed A on its own catalog C1 beside B on C2; inference is shared.

    Each catalog network holds its two cores and its own release's API.
    The returned list records every recheck of C1's sealed records.
    """
    host, baseline, leased, lease, _verified = evidence(test)
    core, context, runtime, network = own_catalog(test)
    member = copy.deepcopy(network)
    member["Containers"][PEER_API] = {"Name": "not-authority"}
    peer, rows, networks = routed_release(catalog_network=member)
    rechecks = []
    host.peer = replace(
        peer,
        catalog=release_peer.Catalog(
            context=context,
            authority={
                "catalog_identity": {
                    key: peer.lease[key] for key in client_lease.CATALOG_FIELDS
                },
                "runtime": runtime,
            },
            images=core["core_images"],
            inspections=core["core_image_inspections"],
            recheck=lambda: rechecks.append(True),
        ),
    )
    inference = [
        item["name"] for item in host.inference_compose["networks"].values()
    ]
    for groups, named in (baseline, leased):
        groups[peer.project] = copy.deepcopy(rows)
        groups[context["plan"]["project"]] = copy.deepcopy(
            core["core_containers"]
        )
        for item in [*networks, member]:
            named[item["Name"]] = copy.deepcopy(item)
        for name in inference:
            named[name]["Containers"][PEER_API] = {"Name": "not-authority"}
        add_sessions(host.compose, groups, named)
    return host, baseline, leased, lease, rechecks


def docker_view(snapshot, peer):
    """Split the gateway back into its own Compose project for collect."""
    groups, networks = copy.deepcopy(snapshot)
    rows = groups[peer.project]
    groups[composition.GATEWAY_PROJECT] = [
        row for row in rows if row["Id"] == peer.gateway_id
    ]
    groups[peer.project] = [
        row for row in rows if row["Id"] != peer.gateway_id
    ]
    return groups, networks


class SnapshotDocker:
    """Exercise the host collector's real unfiltered inspect/ls argument
    flow.
    """

    def __init__(self, values):
        self.groups, self.networks = copy.deepcopy(values)
        self.calls = []
        self.extra_ids = []
        self.extra_networks = []
        self.reverse = True

    def call(self, arguments, *, timeout=30):
        self.calls.append((list(arguments), timeout))
        if "--format" in arguments and arguments[0] == "ps":
            # Bulk inventory; extra IDs join the first (catalog) project.
            rows = [
                {"Id": row["Id"], "Project": project}
                for project, group in self.groups.items()
                for row in group
            ]
            rows += [
                {"Id": identifier, "Project": next(iter(self.groups))}
                for identifier in self.extra_ids
            ]
            return "".join(json.dumps(row) + "\n" for row in rows).encode()
        if "--filter" not in arguments and arguments[:2] == ["network", "ls"]:
            names = [*self.networks, *self.extra_networks]
            return "".join(
                json.dumps({"Name": name}) + "\n" for name in names
            ).encode()
        if arguments[0] == "ps":
            project = arguments[-1].split("=", 2)[-1]
            ids = [row["Id"] for row in self.groups.get(project, [])]
            ids.extend(self.extra_ids)
            return "".join(identifier + "\n" for identifier in ids).encode()
        if arguments[:2] == ["network", "ls"]:
            prefix = arguments[-1].removeprefix("name=")
            names = [name for name in self.networks if name.startswith(prefix)]
            names.extend(self.extra_networks)
            return "".join(
                json.dumps({"ID": "f" * 64, "Name": name}) + "\n"
                for name in names
            ).encode()
        if arguments[0] == "inspect":
            rows = {
                row["Id"]: row
                for group in self.groups.values()
                for row in group
            }
            result = [rows[identifier] for identifier in arguments[1:]]
        elif arguments[:2] == ["network", "inspect"]:
            result = [self.networks[name] for name in arguments[2:]]
        else:
            raise AssertionError("unexpected Docker operation")
        if self.reverse:
            result.reverse()
        return json.dumps(result).encode()


class ReleaseHostIntegrationTests(unittest.TestCase):
    def test_custom_session_project_is_collected_and_bound_to_the_lease(self):
        project = "rehearsal_sessions"
        host, _, leased, expected, _ = evidence(self, session_project=project)
        host.docker = SnapshotDocker(leased)
        network = "rehearsal_sessions_private"
        self.assertIn(network, expected["network_ids"])
        host.docker.networks["other_" + network] = {"Name": "other_" + network}
        host.lease = host.make_lease(host.collect(clients=True))
        host.observe()
        self.assertEqual(host.lease, expected)

    def test_baseline_to_actual_lease_proves_all_three_planes_without_mutation(
        self,
    ):
        host, baseline, leased, expected_lease, verified = evidence(self)
        original = copy.deepcopy((baseline, leased))
        baseline_result = host.observe(snapshot=baseline)
        self.assertEqual(baseline_result[0], host.authority["runtime"])
        self.assertIsNone(host.last[1])
        host.lease = host.make_lease(leased)
        self.assertEqual(host.lease, expected_lease)
        result = host.observe(snapshot=leased)
        self.assertEqual(result[0], host.authority["runtime"])
        gpu, cpu = host.last
        self.assertEqual(
            gpu["api_container_id"], host.lease["api_container_id"]
        )
        self.assertEqual(gpu["client_lease_sha256"], cpu["lease_sha256"])
        self.assertEqual(
            cpu["lease_sha256"], client_lease.lease_digest(host.lease)
        )
        self.assertEqual(
            set(cpu["container_ids"]),
            {"web", "conversation-api", "filtered-embedding"},
        )
        self.assertEqual(len(verified), 2)
        self.assertEqual((baseline, leased), original)
        self.assertNotIn("Env", json.dumps(host.last))
        self.assertNotIn("/srv", json.dumps(host.last))
        self.assertNotIn("never-save-this-value", json.dumps(host.last))

    def test_changed_volume_receipts_cannot_authorize_runtime(self):
        for filename in (
            "admin-image.json",
            "volume-started.json",
            "volume.json",
        ):
            with self.subTest(filename=filename):
                host, baseline, _leased, _lease, _verified = evidence(self)
                record = release.execution.read_record(
                    host.context["root"], filename
                )
                field = (
                    "image_id"
                    if filename == "admin-image.json"
                    else "helper_image_id"
                )
                record[field] = "sha256:" + "f" * 64
                release.execution.write_record(
                    host.context["root"], filename, record, replace=True
                )
                with self.assertRaisesRegex(
                    ValueError, "catalog_volume_receipt_changed"
                ):
                    host.observe(snapshot=baseline)
                self.assertIsNone(host.last)

    def test_actual_index_volume_mount_must_match_sealed_storage(self):
        for field, changed in (
            ("Name", "unknown-index"),
            ("Source", "/different/docker/volume"),
            ("Driver", "unknown"),
            ("Destination", "/different/index"),
            ("RW", False),
            ("Type", "bind"),
        ):
            with self.subTest(field=field):
                host, baseline, _leased, _lease, _verified = evidence(self)
                index = next(
                    row
                    for row in baseline[0][host.context["plan"]["project"]]
                    if row["Config"]["Labels"]["com.docker.compose.service"]
                    == "opensearch-search"
                )
                mount = next(
                    mount
                    for mount in index["Mounts"]
                    if mount["Destination"] == "/usr/share/opensearch/data"
                )
                mount[field] = changed
                with self.assertRaisesRegex(
                    ValueError, "catalog_runtime_volume_binding_changed"
                ):
                    host.observe(snapshot=baseline)
                self.assertIsNone(host.last)

    def test_unleased_api_on_catalog_or_gpu_network_is_not_adopted(self):
        for network_kind in ("catalog", "inference", "ranking"):
            with self.subTest(network_kind=network_kind):
                host, baseline, leased, expected, _verified = evidence(self)
                name = next(
                    name
                    for name in leased[1]
                    if name.endswith(
                        {
                            "catalog": "_search_backend",
                            "inference": "_inference",
                            "ranking": "_ranking",
                        }[network_kind]
                    )
                )
                baseline[1][name]["Containers"][
                    expected["api_container_id"]
                ] = {}
                with self.assertRaises(ValueError):
                    host.observe(snapshot=baseline)

    def test_every_plane_rejects_unknown_unfiltered_network_peer(self):
        for network_kind in (
            "catalog",
            "inference",
            "ranking",
            "website",
            "sessions",
        ):
            with self.subTest(network_kind=network_kind):
                host, _baseline, leased, _expected, _verified = evidence(self)
                host.lease = host.make_lease(leased)
                suffix = {
                    "catalog": "_search_backend",
                    "inference": "_inference",
                    "ranking": "_ranking",
                    "website": "_website",
                    "sessions": "_private",
                }[network_kind]
                name = next(
                    name for name in leased[1] if name.endswith(suffix)
                )
                leased[1][name]["Containers"]["f" * 64] = {
                    "Name": "unknown-helper"
                }
                with self.assertRaises(ValueError):
                    host.observe(snapshot=leased)

    def test_api_replacement_capability_and_catalog_identity_drift_reject(
        self,
    ):
        for kind in (
            "replacement",
            "gpu",
            "environment",
            "catalog_id",
            "invalid_pid",
        ):
            with self.subTest(kind=kind):
                host, _baseline, leased, _expected, _verified = evidence(self)
                host.lease = host.make_lease(leased)
                api = next(
                    row
                    for row in leased[0][host.compose["name"]]
                    if row["Id"] == host.lease["api_container_id"]
                )
                if kind == "replacement":
                    api["Id"] = "f" * 64
                elif kind == "gpu":
                    api["HostConfig"]["DeviceRequests"] = [
                        {"Driver": "nvidia"}
                    ]
                elif kind == "environment":
                    api["Config"]["Env"].append(
                        "UNKNOWN_SECRET=never-save-this-value"
                    )
                elif kind == "catalog_id":
                    host.lease["catalog_network_id"] = "f" * 64
                else:
                    api["State"]["Pid"] = 0
                with self.assertRaises(ValueError):
                    host.observe(snapshot=leased)

    def test_gpu_process_restart_cannot_match_sealed_baseline_receipt(self):
        for field, value in (
            ("Pid", 9999),
            ("StartedAt", "2026-10-12T12:00:00Z"),
        ):
            with self.subTest(field=field):
                host, _baseline, leased, _expected, _verified = evidence(self)
                host.lease = host.make_lease(leased)
                row = leased[0][host.inference_compose["name"]][0]
                row["State"][field] = value
                with self.assertRaisesRegex(
                    release.ReleaseError, "release_inference_receipt_changed"
                ):
                    host.observe(snapshot=leased)

    def test_cpu_pid_restart_changes_proof_for_post_acceptance_fence(self):
        for service in ("conversation-api", "web", "filtered-embedding"):
            with self.subTest(service=service):
                host, _baseline, leased, _expected, _verified = evidence(self)
                host.lease = host.make_lease(leased)
                host.observe(snapshot=leased)
                before = copy.deepcopy(host.last[1])
                row = next(
                    row
                    for row in leased[0][host.compose["name"]]
                    if row["Config"]["Labels"]["com.docker.compose.service"]
                    == service
                )
                row["State"]["Pid"] += 1
                host.observe(snapshot=leased)
                self.assertNotEqual(
                    host.last[1]["start_identity_sha256"],
                    before["start_identity_sha256"],
                )
                with self.assertRaisesRegex(
                    release.ReleaseError, "changed_during_acceptance"
                ):
                    release._same(
                        host.last[1],
                        before,
                        "release_runtime_changed_during_acceptance",
                    )

    def test_gpu_trace_authority_uses_the_verified_release(self):
        directory = Path("/private/traces")
        host, baseline, leased, _expected, _verified = evidence(
            self, trace_directory=directory
        )
        config = product()
        with mock.patch.object(release.inference, "_gpu") as check:
            host.observe(snapshot=baseline)
            host.verify_gpu_ownership(config, None)
            self.assertEqual(check.call_args.kwargs["trace_binds"], ())

            host.lease = host.make_lease(leased)
            host.observe(snapshot=leased)
            host.verify_gpu_ownership(config, None)
            self.assertEqual(
                check.call_args.kwargs["trace_binds"],
                (
                    TraceBindProof(
                        host.last[1]["container_ids"]["web"],
                        host.images["web"]["Id"],
                        str(directory),
                    ),
                ),
            )

    def test_collect_handles_shuffled_rows_and_observe_uses_real_validators(
        self,
    ):
        host, baseline, leased, expected, _verified = evidence(self)
        host.docker = SnapshotDocker(baseline)
        collected = host.collect(clients=False)
        host.observe(snapshot=collected)
        self.assertEqual(
            host.last[0]["container_ids"],
            {
                row["Config"]["Labels"]["com.docker.compose.service"]: row[
                    "Id"
                ]
                for row in baseline[0][host.inference_compose["name"]]
            },
        )
        host.docker = SnapshotDocker(leased)
        collected = host.collect(clients=True)
        host.lease = host.make_lease(collected)
        self.assertEqual(host.lease, expected)
        host.observe()
        self.assertIsNotNone(host.last[1])
        self.assertEqual(len(collected[0]), 4)
        self.assertEqual(len(collected[1]), 5)
        # Actual peer maps are never filtered before any pure plane validator.
        for name, network in collected[1].items():
            self.assertEqual(
                network["Containers"], leased[1][name]["Containers"]
            )

    def test_collector_rejects_extra_project_container_or_network(self):
        for kind in ("container", "network"):
            with self.subTest(kind=kind):
                host, baseline, _leased, _expected, _verified = evidence(self)
                host.docker = SnapshotDocker(baseline)
                if kind == "container":
                    host.docker.extra_ids = ["f" * 64]
                else:
                    host.docker.extra_networks = [
                        host.context["plan"]["project"] + "_unknown"
                    ]
                with self.assertRaises(ValueError):
                    host.collect(clients=False)

    def test_make_lease_does_not_adopt_absent_or_duplicate_api(self):
        for kind in ("absent", "duplicate"):
            with self.subTest(kind=kind):
                host, _baseline, leased, _expected, _verified = evidence(self)
                rows = leased[0][host.compose["name"]]
                api = next(
                    row
                    for row in rows
                    if row["Config"]["Labels"]["com.docker.compose.service"]
                    == "conversation-api"
                )
                if kind == "absent":
                    rows.remove(api)
                else:
                    rows.append(copy.deepcopy(api))
                with self.assertRaisesRegex(
                    release.ReleaseError, "release_api_identity_changed"
                ):
                    host.make_lease(leased)


class ReleaseBesideRoutedPeerTests(unittest.TestCase):
    """B starts while the gateway still routes A; A must stay unchanged."""

    def reject(self, host, snapshot, code):
        with self.assertRaisesRegex(ValueError, "^" + code + "$"):
            host.observe(snapshot=snapshot)

    def test_both_releases_are_proved_together_and_b_leases_only_its_own(
        self,
    ):
        host, baseline, leased, expected_lease, verified = peer_evidence(self)
        original = copy.deepcopy((baseline, leased))
        result = host.observe(snapshot=baseline)
        self.assertEqual(result[0], host.authority["runtime"])
        self.assertIsNone(host.last[1])
        self.assertEqual(host.last[0]["api_container_ids"], [PEER_API])
        host.lease = host.make_lease(leased)
        self.assertEqual(host.lease, expected_lease)
        result = host.observe(snapshot=leased)
        self.assertEqual(result[0], host.authority["runtime"])
        gpu, cpu = host.last
        self.assertEqual(
            gpu["api_container_ids"],
            sorted([PEER_API, host.lease["api_container_id"]]),
        )
        self.assertIn(cpu["lease_sha256"], gpu["client_lease_sha256s"])
        self.assertEqual(
            set(cpu["container_ids"].values()),
            {row["Id"] for row in leased[0][host.compose["name"]]},
        )
        self.assertEqual(len(verified), 2)
        self.assertEqual((baseline, leased), original)

    def test_without_peer_mode_the_routed_release_is_an_unknown_peer(self):
        host, baseline, leased, _lease, _verified = peer_evidence(self)
        host.peer = None
        with self.assertRaises(ValueError):
            host.observe(snapshot=baseline)

    def test_routed_release_or_gateway_change_is_refused(self):
        for kind in ("api_restart", "gateway_restart", "web_restart"):
            with self.subTest(kind=kind):
                host, _baseline, leased, lease, _verified = peer_evidence(self)
                host.lease = lease
                rows = leased[0][host.peer.project]
                target = {
                    "api_restart": PEER_API,
                    "gateway_restart": GATEWAY,
                    "web_restart": PEER_CPU[0],
                }[kind]
                row = next(row for row in rows if row["Id"] == target)
                row["State"]["Pid"] += 100
                self.reject(host, leased, "release_peer_runtime_changed")

    def test_third_api_or_b_on_the_routed_website_is_refused(self):
        for kind in ("third", "website"):
            with self.subTest(kind=kind):
                host, _baseline, leased, lease, _verified = peer_evidence(self)
                host.lease = lease
                networks = leased[1]
                if kind == "third":
                    networks[
                        host.context["plan"]["project"] + "_search_backend"
                    ]["Containers"]["f" * 64] = {}
                else:
                    networks[host.peer.website]["Containers"][
                        lease["api_container_id"]
                    ] = {}
                with self.assertRaises(ValueError):
                    host.observe(snapshot=leased)

    def test_faults_outside_the_routed_release_keep_their_own_codes(self):
        """A fault in B or a third client must not blame the live release."""
        for kind in ("third", "b_resources"):
            with self.subTest(kind=kind):
                host, _baseline, leased, lease, _verified = peer_evidence(self)
                host.lease = lease
                if kind == "third":
                    leased[1][
                        host.context["plan"]["project"] + "_search_backend"
                    ]["Containers"]["f" * 64] = {}
                else:
                    api = next(
                        row
                        for row in leased[0][host.compose["name"]]
                        if row["Id"] == lease["api_container_id"]
                    )
                    api["HostConfig"]["Memory"] += 1
                with self.assertRaises(ValueError) as raised:
                    host.observe(snapshot=leased)
                self.assertNotIn("release_peer", str(raised.exception))

    def test_peer_on_another_catalog_is_refused(self):
        host, baseline, _leased, _lease, _verified = peer_evidence(self)
        lease = copy.deepcopy(host.peer.lease)
        lease["physical_index"] = "fess.20261009050000"
        object.__setattr__(host.peer, "lease", lease)
        self.reject(host, baseline, "release_peer_catalog_not_shared")

    def test_collect_reads_the_routed_release_and_gateway_in_one_snapshot(
        self,
    ):
        host, baseline, leased, expected, _verified = peer_evidence(self)
        host.docker = SnapshotDocker(docker_view(baseline, host.peer))
        host.observe(snapshot=host.collect(clients=False))
        host.docker = SnapshotDocker(docker_view(leased, host.peer))
        collected = host.collect(clients=True)
        host.lease = host.make_lease(collected)
        self.assertEqual(host.lease, expected)
        host.observe()
        self.assertEqual(len(collected[0][host.peer.project]), 4)
        self.assertEqual(set(collected[1]), set(leased[1]))
        for name, network in collected[1].items():
            self.assertEqual(
                network["Containers"], leased[1][name]["Containers"]
            )

    def test_collect_refuses_a_changed_gateway_project(self):
        for kind in ("container", "network", "missing"):
            with self.subTest(kind=kind):
                host, baseline, _leased, _expected, _verified = peer_evidence(
                    self
                )
                groups, networks = docker_view(baseline, host.peer)
                if kind == "container":
                    extra = copy.deepcopy(
                        groups[composition.GATEWAY_PROJECT][0]
                    )
                    extra["Id"] = "f" * 64
                    groups[composition.GATEWAY_PROJECT].append(extra)
                elif kind == "network":
                    networks[composition.GATEWAY_PROJECT + "_other"] = {}
                else:
                    groups[composition.GATEWAY_PROJECT] = []
                host.docker = SnapshotDocker((groups, networks))
                with self.assertRaisesRegex(
                    release.ReleaseError, "^release_peer_gateway_changed$"
                ):
                    host.collect(clients=False)


class ReleaseBesideStandbyPeerTests(unittest.TestCase):
    """After a switch, the previous release keeps running without a
    gateway; it must stay exactly the release its start proved."""

    def test_standby_peer_is_proved_without_a_gateway(self):
        host, baseline, leased, expected_lease, _verified = standby_evidence(
            self
        )
        host.observe(snapshot=baseline)
        host.lease = host.make_lease(leased)
        self.assertEqual(host.lease, expected_lease)
        host.observe(snapshot=leased)
        self.assertEqual(
            host.last[0]["api_container_ids"],
            sorted([PEER_API, host.lease["api_container_id"]]),
        )

    def test_standby_peer_with_a_gateway_left_running_is_refused(self):
        host, baseline, _leased, _lease, _verified = peer_evidence(self)
        host.peer = host.peer.unrouted()
        with self.assertRaises(ValueError):
            host.observe(snapshot=baseline)

    def test_standby_peer_change_is_refused(self):
        for kind in ("api_restart", "web_restart", "proof"):
            with self.subTest(kind=kind):
                host, _baseline, leased, lease, _verified = standby_evidence(
                    self
                )
                host.lease = lease
                rows = leased[0][host.peer.project]
                if kind == "proof":
                    proof = copy.deepcopy(host.peer.release_proof)
                    proof["start_identity_sha256"] = "0" * 64
                    object.__setattr__(host.peer, "release_proof", proof)
                else:
                    target = PEER_API if kind == "api_restart" else PEER_CPU[0]
                    row = next(row for row in rows if row["Id"] == target)
                    row["State"]["Pid"] += 100
                with self.assertRaisesRegex(
                    ValueError, "^release_peer_runtime_changed$"
                ):
                    host.observe(snapshot=leased)


class ReleaseBesideOwnCatalogTests(unittest.TestCase):
    """B on a new catalog slot beside A on its own; inference is shared."""

    def reject(self, host, snapshot, code):
        with self.assertRaisesRegex(ValueError, "^" + code + "$"):
            host.observe(snapshot=snapshot)

    def test_each_catalog_is_proved_with_only_its_own_release(self):
        host, baseline, leased, expected_lease, rechecks = separate_evidence(
            self
        )
        original = copy.deepcopy((baseline, leased))
        result = host.observe(snapshot=baseline)
        self.assertEqual(result[0], host.authority["runtime"])
        self.assertEqual(
            host.peer_catalog[0], host.peer.catalog.authority["runtime"]
        )
        host.lease = host.make_lease(leased)
        # B leases its own catalog only, never A's.
        self.assertEqual(host.lease, expected_lease)
        result = host.observe(snapshot=leased)
        self.assertEqual(result[0], host.authority["runtime"])
        gpu, _cpu = host.last
        self.assertEqual(
            gpu["api_container_ids"],
            sorted([PEER_API, host.lease["api_container_id"]]),
        )
        self.assertEqual(len(rechecks), 2)
        self.assertEqual((baseline, leased), original)

    def test_a_third_client_or_a_release_on_the_other_catalog_is_refused(
        self,
    ):
        for kind in ("third_on_a", "b_on_a", "a_on_b", "early_on_b"):
            with self.subTest(kind=kind):
                host, baseline, leased, lease, _rechecks = separate_evidence(
                    self
                )
                snapshot = baseline if kind == "early_on_b" else leased
                if kind != "early_on_b":
                    host.lease = lease
                a_catalog = snapshot[1][host.peer.catalog.network]
                b_catalog = snapshot[1][
                    host.context["plan"]["project"] + "_search_backend"
                ]
                if kind == "third_on_a":
                    a_catalog["Containers"]["f" * 64] = {}
                elif kind == "b_on_a":
                    a_catalog["Containers"][lease["api_container_id"]] = {}
                elif kind == "a_on_b":
                    b_catalog["Containers"][PEER_API] = {}
                else:
                    b_catalog["Containers"]["f" * 64] = {}
                with self.assertRaises(ValueError):
                    host.observe(snapshot=snapshot)

    def test_a_changed_peer_catalog_is_refused(self):
        for kind in ("runtime", "identity", "records"):
            with self.subTest(kind=kind):
                host, _baseline, leased, lease, _rechecks = separate_evidence(
                    self
                )
                host.lease = lease
                catalog = host.peer.catalog
                authority = copy.deepcopy(catalog.authority)
                recheck = catalog.recheck
                if kind == "runtime":
                    authority["runtime"]["network_id"] = "0" * 64
                elif kind == "identity":
                    authority["catalog_identity"]["access_sha256"] = "0" * 64
                else:

                    def recheck():
                        raise release_peer.PeerError(
                            "release_peer_catalog_changed"
                        )

                host.peer = replace(
                    host.peer,
                    catalog=replace(
                        catalog, authority=authority, recheck=recheck
                    ),
                )
                self.reject(host, leased, "release_peer_catalog_changed")

    def test_a_peer_on_another_catalog_needs_that_catalog_loaded(self):
        host, baseline, _leased, _lease, _rechecks = separate_evidence(self)
        host.peer = replace(host.peer, catalog=None)
        with self.assertRaises(ValueError):
            host.observe(snapshot=baseline)

    def test_collect_reads_both_catalogs_in_one_snapshot(self):
        host, baseline, leased, expected, _rechecks = separate_evidence(self)
        host.docker = SnapshotDocker(docker_view(baseline, host.peer))
        collected = host.collect(clients=False)
        self.assertEqual(
            {row["Id"] for row in collected[0][host.peer.catalog.project]},
            {*OWN_CORES.values(), OWN_EMBEDDING},
        )
        self.assertIn(host.peer.catalog.network, collected[1])
        host.observe(snapshot=collected)
        host.docker = SnapshotDocker(docker_view(leased, host.peer))
        host.lease = host.make_lease(host.collect(clients=True))
        self.assertEqual(host.lease, expected)
        host.observe()

    def test_standby_peer_keeps_its_own_catalog(self):
        """After a switch A runs on as standby; C1 stays proved."""
        host, baseline, leased, lease, _rechecks = separate_evidence(self)
        host.peer = host.peer.unrouted()
        ingress = composition.GATEWAY_PROJECT + "_ingress"
        for groups, named in (baseline, leased):
            groups[host.peer.project] = [
                row
                for row in groups[host.peer.project]
                if row["Id"] != GATEWAY
            ]
            named.pop(ingress)
            for network in named.values():
                network["Containers"].pop(GATEWAY, None)
        host.lease = lease
        host.observe(snapshot=leased)
        self.assertEqual(
            host.peer_catalog[0], host.peer.catalog.authority["runtime"]
        )

    def test_peer_query_authority_reads_the_same_host_snapshot(self):
        host, _baseline, leased, lease, _rechecks = separate_evidence(self)
        host.lease = lease
        host.docker = SnapshotDocker(docker_view(leased, host.peer))
        observed = []

        def verify(context, *, observe_runtime):
            observed.append((context, observe_runtime(context)))
            return answer

        answer = host.peer.catalog.authority
        with mock.patch.object(
            release.query, "verify_authority", side_effect=verify
        ):
            host.verify_peer_authority()
            context, (proof, rows, network) = observed[0]
            self.assertIs(context, host.peer.catalog.context)
            self.assertEqual(proof, host.peer.catalog.authority["runtime"])
            self.assertEqual(network["Id"], OWN_NETWORK)
            answer = {"changed": True}
            with self.assertRaisesRegex(
                release.ReleaseError, "^release_peer_catalog_changed$"
            ):
                host.verify_peer_authority()
            # A peer on this release's catalog needs no second check.
            observed.clear()
            host.peer = replace(host.peer, catalog=None)
            host.verify_peer_authority()
            self.assertEqual(observed, [])


if __name__ == "__main__":
    unittest.main()
