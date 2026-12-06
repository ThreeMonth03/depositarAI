"""Start a release beside the release the gateway routes.

While the gateway routes release A, a new release B may start next to it.
B's operator proves A from A's own sealed records: the active pointer, A's
release slot and the gateway preparation and activation receipts. Nothing is
read from A's checkout. While B starts, A must keep exactly the routed proof
its activation recorded. Both API clients are validated together with the
existing two-client checks, so a third client or an unknown peer is still
refused.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, replace
import hashlib
import os

from search.operations.catalog import client_lease, execution
from search.operations.deployment import composition
from search.operations.deployment.gateway import bindings
from search.operations.deployment.gateway import preparation as gateway
from search.operations.deployment.gateway import runtime as gateway_runtime
from search.operations.deployment.images import authority as image_evidence
from search.operations.deployment.images import build as image_build
from search.operations.deployment.release import runtime as release_runtime
from search.operations.deployment.runtime_docker import InferenceError
from search.operations.shared import private_io


INGRESS = composition.GATEWAY_PROJECT + "_ingress"
POINTER_FIELDS = {
    "schema_version",
    "status",
    "revision",
    "project",
    "release_project",
    "bundle_id",
    "manifest_sha256",
    "activation_complete_sha256",
    "active_changed",
}
RELEASE_FILES = {"started.json", "compose.json", "lease.json", "complete.json"}
RELEASE_PROOF = (
    "container_ids",
    "network_ids",
    "start_identity_sha256",
    "lease_sha256",
)
ROLES = ("conversation-api", "filtered-embedding", "web")
# Closed codes the CLI may report; a test keeps this in step with every
# literal passed to _require.
ERROR_CODES = frozenset(
    "release_peer_" + code
    for code in (
        "api_identity_changed",
        "catalog_not_shared",
        "image_changed",
        "images_unverified",
        "inference_not_shared",
        "pointer_unsupported",
        "profile_incompatible",
        "records_invalid",
        "runtime_changed",
        "standby_recorded",
        "switch_open",
    )
)


class PeerError(ValueError):
    """Fixed diagnostics; never raw records, Docker output or paths."""


def _require(condition, code):
    if not condition:
        raise PeerError(code)


@dataclass(frozen=True)
class Peer:
    """Release A as its own sealed records describe it.

    A routed peer keeps its gateway and exactly its routed proof. Once a
    switch removes that gateway, the peer runs on as standby and must keep
    the release proof it started with.
    """

    pointer: dict
    compose: dict
    images: dict
    lease: dict
    image_proof: dict
    gateway_compose: dict
    gateway_image: dict
    gateway_image_proof: dict
    gateway_id: str
    ingress_id: str
    release_proof: dict
    routed_proof: dict
    routed: bool = True

    def unrouted(self):
        """The same release after its gateway has been removed."""
        return replace(self, routed=False)

    @property
    def project(self):
        return self.compose["name"]

    @property
    def website(self):
        return self.compose["networks"]["website"]["name"]

    def catalog_identity(self, shared):
        """A's own catalog identity, which must name the shared catalog."""
        identity = {
            key: self.lease[key]
            for key in client_lease.CATALOG_FIELDS | {"catalog_revision"}
            if key in self.lease
        }
        _require(
            all(
                identity[key] == shared.get(key)
                for key in client_lease.CATALOG_FIELDS
            ),
            "release_peer_catalog_not_shared",
        )
        return identity

    def member(self, rows, shared_identity, catalog_network):
        """A's registered client record, from one host snapshot."""
        api = [
            row
            for row in rows
            if type(row) is dict
            and row.get("Id") == self.lease["api_container_id"]
        ]
        _require(len(api) == 1, "release_peer_api_identity_changed")
        return {
            "lease": self.lease,
            "catalog_identity": self.catalog_identity(shared_identity),
            "release_compose": self.compose,
            "image_proof": self.image_proof,
            "image_environment": self.images["conversation-api"]["Config"][
                "Env"
            ],
            "api_container": api[0],
            "catalog_network": catalog_network,
        }

    def validate(self, rows, networks, clients, member):
        """Prove A unchanged since its activation, or its start as standby."""
        if not self.routed:
            return self._standby(rows, networks, clients, member)
        try:
            proof = gateway_runtime.validate_runtime(
                self.compose,
                self.images,
                rows,
                [networks[self.website], networks[INGRESS]],
                self.lease,
                gateway_compose=self.gateway_compose,
                gateway_image=self.gateway_image,
                gateway_image_proof=self.gateway_image_proof,
                gateway_container_id=self.gateway_id,
                ingress_network_id=self.ingress_id,
                release_proof=self.release_proof,
                catalog_identity=member["catalog_identity"],
                image_proof=self.image_proof,
                image_environment=member["image_environment"],
                catalog_network=member["catalog_network"],
                shared_clients=clients,
            )
        except gateway_runtime.GatewayRuntimeError:
            raise PeerError("release_peer_runtime_changed") from None
        _require(
            private_io.canonical(proof)
            == private_io.canonical(self.routed_proof),
            "release_peer_runtime_changed",
        )
        return proof

    def _standby(self, rows, networks, clients, member):
        try:
            proof = release_runtime.validate_runtime(
                self.compose,
                self.images,
                rows,
                [networks[self.website]],
                self.lease,
                catalog_identity=member["catalog_identity"],
                image_proof=self.image_proof,
                image_environment=member["image_environment"],
                catalog_network=member["catalog_network"],
                shared_clients=clients,
            )
        except (release_runtime.ReleaseRuntimeError, client_lease.LeaseError):
            raise PeerError("release_peer_runtime_changed") from None
        _require(
            {key: proof.get(key) for key in RELEASE_PROOF}
            == self.release_proof,
            "release_peer_runtime_changed",
        )
        return proof


def read_pointer(store):
    """Return the active pointer, or None when nothing is routed."""
    if "active.json" not in os.listdir(store.fd):
        return None
    pointer = store.read("active.json")
    _require(
        type(pointer) is dict
        and set(pointer) == POINTER_FIELDS
        and pointer["schema_version"] == 1
        and pointer["status"] == "gateway_active"
        and pointer["project"] == composition.GATEWAY_PROJECT,
        "release_peer_pointer_unsupported",
    )
    return pointer


def require_standby_free(store, project):
    """Refuse during a switch, or while another release owns the standby.

    That release still runs beside the routed one, so starting this release
    would add a third client.
    """
    _require(
        bindings.JOURNAL not in os.listdir(store.fd),
        "release_peer_switch_open",
    )
    standby = bindings.standby_release(store)
    _require(
        standby is None or standby["release_project"] == project,
        "release_peer_standby_recorded",
    )


def _records(parent_fd, name, files):
    descriptor = private_io.open_child_directory(parent_fd, name)
    try:
        _require(
            set(os.listdir(descriptor)) >= files,
            "release_peer_records_invalid",
        )
        return {
            filename: image_build._record(descriptor, filename)
            for filename in files
        }
    finally:
        os.close(descriptor)


def _release(store, pointer):
    parent = private_io.open_child_directory(store.fd, "releases")
    try:
        name = pointer["release_project"].removeprefix("depositar-ai-")
        _require(name in os.listdir(parent), "release_peer_records_invalid")
        records = _records(parent, name, RELEASE_FILES)
    finally:
        os.close(parent)
    complete, started = records["complete.json"], records["started.json"]
    _require(
        type(complete) is dict
        and type(started) is dict
        and complete.get("status") == "private_release_running"
        and complete.get("project") == pointer["release_project"]
        and complete.get("revision") == pointer["revision"]
        and all(complete.get(key) == value for key, value in started.items())
        and execution.digest_record(records["compose.json"])
        == complete.get("compose_sha256")
        and client_lease.lease_digest(records["lease.json"])
        == complete.get("lease_sha256"),
        "release_peer_records_invalid",
    )
    return records


def _gateway(store, pointer):
    root = private_io.open_child_directory(store.fd, "gateway")
    try:
        _require(
            set(os.listdir(root)) >= gateway.FILES | {"activation"},
            "release_peer_records_invalid",
        )
        records = {
            filename: image_build._record(root, filename)
            for filename in ("compose.json", "prepared.json")
        }
        activation = _records(root, "activation", {"complete.json"})
        routes = private_io.open_child_directory(root, "routes")
        try:
            route = private_io.read_file(
                routes,
                "active.conf",
                mode=0o600,
                max_bytes=gateway.MAX_ROUTE_BYTES,
            )
        finally:
            os.close(routes)
    finally:
        os.close(root)
    result = activation["complete.json"]
    _require(
        type(result) is dict
        and execution.digest_record(result)
        == pointer["activation_complete_sha256"]
        and result.get("status") == "gateway_active"
        and result.get("release_project") == pointer["release_project"]
        and result.get("revision") == pointer["revision"]
        and type(result.get("proof")) is dict
        and execution.digest_record(records["prepared.json"])
        == result.get("prepared_sha256")
        and hashlib.sha256(route).hexdigest() == result.get("route_sha256"),
        "release_peer_records_invalid",
    )
    return records["compose.json"], records["prepared.json"], result["proof"]


def _inspect(docker, image_id, config_sha256=None):
    image = docker.inspect(image_id)
    _require(
        image.get("Id") == image_id
        and (
            config_sha256 is None
            or execution.digest_record(image.get("Config")) == config_sha256
        ),
        "release_peer_image_changed",
    )
    return image


def _require_profile(peer, plans, authority):
    """A's sealed compose files must be what B's renderer makes for A.

    B checks A's running containers with B's own rendering rules. When the
    two revisions render a release or the gateway differently, that check
    would report A as changed, so the start is refused up front.
    """
    compose = copy.deepcopy(plans["release"])
    for role, image in peer.images.items():
        service = compose["services"][role]
        service["image"] = image["Id"]
        if role != "filtered-embedding":
            service["labels"] = release_runtime._labels(
                peer.lease, role, authority["images"][role]["source_sha256"]
            )
    routed = copy.deepcopy(plans["gateway"])
    routed["services"][gateway_runtime.ROLE].update(
        image=peer.gateway_image_proof["image_id"],
        labels=release_runtime._labels(
            peer.lease,
            gateway_runtime.ROLE,
            peer.gateway_image_proof["source_sha256"],
        ),
    )
    _require(
        private_io.canonical(compose) == private_io.canonical(peer.compose)
        and private_io.canonical(routed)
        == private_io.canonical(peer.gateway_compose),
        "release_peer_profile_incompatible",
    )


def load(config, store, docker, pointer, *, identity, source_plan, render):
    """Return routed release A for new release B, or None.

    ``pointer`` is the caller's read_pointer result. None when nothing is
    routed, or when B is itself the routed release; both keep the existing
    single-release rules. B must use A's catalog. ``render(revision)``
    returns B's renderer output for a revision.
    """
    if pointer is None or pointer["release_project"] == identity["project"]:
        return None
    _require(
        pointer["bundle_id"] == identity["bundle_id"]
        and pointer["manifest_sha256"] == identity["manifest_sha256"],
        "release_peer_catalog_not_shared",
    )
    gateway_compose, prepared, routed = _gateway(store, pointer)
    return _peer(
        config,
        store,
        docker,
        pointer,
        (gateway_compose, prepared.get("gateway_image_proof")),
        routed,
        source_plan=source_plan,
        render=render,
    )


def load_recorded(
    config,
    store,
    docker,
    release,
    binding,
    routed=None,
    *,
    identity,
    source_plan,
    render,
):
    """Return the other release of an interrupted switch from its records.

    A switch recovery cannot read this release from the active pointer:
    its activation may have moved into the journal, or it never completed
    one. ``release`` names its ``release_project`` and ``revision``;
    ``binding`` is the ``(compose.json, prepared.json)`` pair of its gateway
    binding, which must name its release completion. ``routed`` is the
    proof recorded when its gateway started, while that gateway still runs;
    without it the release runs as standby with no gateway.
    """
    _require(
        release["release_project"] != identity["project"],
        "release_peer_records_invalid",
    )
    gateway_compose, prepared = binding
    complete = _release(store, release)["complete.json"]
    _require(
        prepared.get("release_project") == release["release_project"]
        and prepared.get("release_complete_sha256")
        == execution.digest_record(complete),
        "release_peer_records_invalid",
    )
    return _peer(
        config,
        store,
        docker,
        release,
        (gateway_compose, prepared.get("gateway_image_proof")),
        routed,
        source_plan=source_plan,
        render=render,
    )


def _peer(
    config, store, docker, pointer, gateway, routed, *, source_plan, render
):
    """Build the peer from its release records and gateway binding.

    ``pointer`` supplies its project and revision; ``routed`` is its
    recorded routed proof, or None for a release without a gateway.
    """
    records = _release(store, pointer)
    complete = records["complete.json"]
    gateway_compose, gateway_proof = gateway
    release_proof = {key: complete[key] for key in RELEASE_PROOF}
    _require(
        routed is None
        or client_lease.lease_digest(release_proof)
        == routed.get("release_proof_sha256")
        and client_lease.lease_digest(gateway_compose)
        == routed.get("gateway_compose_sha256")
        and client_lease.lease_digest(gateway_proof)
        == routed.get("gateway_image_proof_sha256"),
        "release_peer_records_invalid",
    )
    try:
        # Also requires B's reranker source to equal A's: both releases use
        # one running inference stack.
        _origin, authority = image_evidence.read_completed_images_at_revision(
            config, store, source_plan, pointer["revision"]
        )
    except InferenceError as error:
        if error.args == ("inference_origin_reranker_source_changed",):
            raise PeerError("release_peer_inference_not_shared") from None
        raise PeerError("release_peer_images_unverified") from None
    image_proof = authority["images"]["conversation-api"]
    _require(
        image_proof["image_id"] == complete["image_ids"]["conversation-api"]
        and authority["source_manifest_sha256"]
        == complete["source_manifest_sha256"],
        "release_peer_images_unverified",
    )
    images = {
        role: _inspect(
            docker,
            complete["image_ids"][role],
            complete["image_config_sha256"][role],
        )
        for role in ROLES
    }
    peer = Peer(
        pointer=pointer,
        compose=records["compose.json"],
        images=images,
        lease=records["lease.json"],
        image_proof=image_proof,
        gateway_compose=gateway_compose,
        gateway_image=_inspect(docker, gateway_proof["image_id"]),
        gateway_image_proof=gateway_proof,
        gateway_id=None
        if routed is None
        else routed["container_ids"][gateway_runtime.ROLE],
        ingress_id=None if routed is None else routed["network_ids"][INGRESS],
        release_proof=release_proof,
        routed_proof=routed,
        routed=routed is not None,
    )
    _require_profile(peer, render(pointer["revision"]), authority)
    return peer
