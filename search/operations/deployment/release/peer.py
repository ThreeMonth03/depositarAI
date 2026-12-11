"""Start a release beside the release the gateway routes.

While the gateway routes release A, a new release B may start next to it.
B's operator proves A from A's own sealed records: the active pointer, A's
release slot and the gateway preparation and activation receipts. Nothing is
read from A's checkout. While B starts, A must keep exactly the routed proof
its activation recorded. Both API clients are validated together with the
existing two-client checks, so a third client or an unknown peer is still
refused.

A and B share the inference service. They may use different catalog slots,
as after a metadata change: the caller then passes ``catalogs``, which
loads A's slot from its own sealed plan and holds that slot's lock. Each
catalog's network must then hold exactly its two core containers and its
one release's API, and every host snapshot proves both catalogs.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
import copy
from dataclasses import dataclass, replace
import hashlib
import os
import re
import subprocess

from search.operations.catalog import backend, client_lease, execution
from search.operations.deployment import composition
from search.operations.deployment.gateway import bindings
from search.operations.deployment.gateway import preparation as gateway
from search.operations.deployment.gateway import runtime as gateway_runtime
from search.operations.deployment.images import authority as image_evidence
from search.operations.deployment.images import build as image_build
from search.operations.deployment.release import catalog_records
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
        "catalog_changed",
        "catalog_not_shared",
        "catalog_unverified",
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


CATALOG_ERRORS = (
    OSError,
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    RecursionError,
    OverflowError,
    subprocess.SubprocessError,
)


def _require(condition, code):
    if not condition:
        raise PeerError(code)


CATALOG_PROJECT = re.compile(
    r"depositar-ai-catalog-([0-9a-f]{12}-[0-9a-f]{12})\Z"
)


@dataclass(frozen=True)
class Catalog:
    """The peer's own catalog slot, verified from its sealed records.

    ``recheck()`` reads its query authority and image records again and
    refuses any change; every host snapshot calls it.
    """

    context: dict
    authority: dict
    images: dict
    inspections: dict
    recheck: object

    @property
    def project(self):
        return self.context["plan"]["project"]

    @property
    def network(self):
        return self.project + "_search_backend"


def catalogs(config, stack, docker, context):
    """Return a loader for a peer's catalog when it is not ``context``'s.

    The loader returns None for a peer on ``context``'s own slot. Another
    slot is verified under its own operation lock, held by ``stack``.
    """

    def load(lease, complete):
        project = lease.get("catalog_project")
        if project == context["plan"]["project"]:
            return None
        try:
            return _catalog(config, stack, docker, context, lease, complete)
        except PeerError:
            raise
        except CATALOG_ERRORS:
            raise PeerError("release_peer_catalog_unverified") from None

    return load


def sealed_plan(state_fd, lease):
    """The sealed plan of the catalog slot ``lease`` names.

    Only the slot's own record is read. Its authority must still be verified
    before it is used.
    """
    project = lease.get("catalog_project")
    match = CATALOG_PROJECT.fullmatch(project if type(project) is str else "")
    _require(match is not None, "release_peer_catalog_unverified")
    with ExitStack() as files:
        descriptor = state_fd
        for name in ("catalogs", match.group(1)):
            descriptor = private_io.open_child_directory(descriptor, name)
            files.callback(os.close, descriptor)
        plan = image_build._record(descriptor, "plan.json")
    _require(
        type(plan) is dict
        and plan.get("project") == project
        and plan.get("manifest_sha256") == lease.get("manifest_sha256"),
        "release_peer_catalog_unverified",
    )
    return plan


def release_lease(store, release):
    """The sealed lease of a completed release.

    ``release`` names its ``release_project`` and ``revision``.
    """
    return _release(store, release)["lease.json"]


def _read_plan(config, lease):
    with ExitStack() as files:
        root = private_io.open_directory(config.state_root)
        files.callback(os.close, root)
        return sealed_plan(root, lease)


def _catalog(config, stack, docker, own, lease, complete):
    plan = _read_plan(config, lease)
    verify_lock = None
    try:
        context = execution.load_context(
            config, plan, repo_root=own["repo"], runner=own["runner"]
        )
    except backend.IncompatibleCatalog:
        context = catalog_records.load(
            config,
            stack,
            plan,
            lease,
            complete,
            repo_root=own["repo"],
            runner=own["runner"],
        )
        verify_lock = context["verify_lock"]
    _require(
        context["plan"]["project"] == lease["catalog_project"]
        and context["bundle"].bundle_id == lease["bundle_id"]
        and context["plan"]["manifest_sha256"] == lease["manifest_sha256"],
        "release_peer_catalog_unverified",
    )
    if verify_lock is None:
        verify_lock = stack.enter_context(
            execution.operation_lock(context, recheck=True)
        )
    _require(_read_plan(config, lease) == plan, "release_peer_catalog_changed")
    authority = catalog_records.read_authority(context)
    images = execution.load_images(context)

    def recheck():
        try:
            verify_lock()
            unchanged = (
                private_io.canonical(_read_plan(config, lease))
                == private_io.canonical(plan)
                and private_io.canonical(
                    catalog_records.read_authority(context)
                )
                == private_io.canonical(authority)
                and private_io.canonical(execution.load_images(context))
                == private_io.canonical(images)
            )
        except CATALOG_ERRORS:
            unchanged = False
        _require(unchanged, "release_peer_catalog_changed")

    return Catalog(
        context=context,
        authority=authority,
        images=images,
        inspections={
            role: docker.inspect(proof["image_id"])
            for role, proof in images.items()
        },
        recheck=recheck,
    )


@contextmanager
def routing_catalog(config, store, plan, read_target, *, repo_root, runner):
    """Load the exact running catalog of a switch or recovery target."""
    with ExitStack() as stack:
        try:
            context = execution.load_context(
                config, plan, repo_root=repo_root, runner=runner
            )
        except backend.IncompatibleCatalog:
            try:
                records = _release(store, read_target())
                context = catalog_records.load(
                    config,
                    stack,
                    plan,
                    records["lease.json"],
                    records["complete.json"],
                    repo_root=repo_root,
                    runner=runner,
                )
                compose = records["compose.json"]
                _require(
                    context["sealed_embedding"]
                    == compose["x-depositar-plan"]["embedding"]
                    and compose["services"]["filtered-embedding"]["volumes"]
                    == [
                        composition._model_mount(
                            config, "embedding", "/models"
                        )
                    ],
                    "release_peer_catalog_unverified",
                )
                context["verify_release_models"] = True
            except CATALOG_ERRORS:
                raise PeerError("release_peer_catalog_unverified") from None
        else:
            stack.enter_context(execution.operation_lock(context))
        yield context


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
    # Its own catalog when it is not the starting release's; see Catalog.
    catalog: Catalog | None = None

    def unrouted(self):
        """The same release after its gateway has been removed."""
        return replace(self, routed=False)

    @property
    def gateway_networks(self):
        return composition.owned_gateway_networks(self.gateway_compose)

    @property
    def private_network_id(self):
        return self.routed_proof["network_ids"].get(
            composition.GATEWAY_PROJECT + "_private"
        )

    @property
    def project(self):
        return self.compose["name"]

    @property
    def website(self):
        return self.compose["networks"]["website"]["name"]

    def catalog_identity(self, shared):
        """A's own catalog identity.

        It must name the shared catalog, or with its own catalog the one
        that catalog's query authority sealed.
        """
        identity = {
            key: self.lease[key]
            for key in client_lease.CATALOG_FIELDS | {"catalog_revision"}
            if key in self.lease
        }
        expected, code = shared, "release_peer_catalog_not_shared"
        if self.catalog is not None:
            expected = self.catalog.authority["catalog_identity"]
            code = "release_peer_catalog_changed"
        _require(
            all(
                identity[key] == expected.get(key)
                for key in client_lease.CATALOG_FIELDS
            ),
            code,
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
                [
                    networks[name]
                    for name in {self.website} | self.gateway_networks
                ],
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
                private_network_id=self.private_network_id,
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


def _require_profile(config, peer, plans, authority, complete):
    """A's sealed compose files must be what B's renderer makes for A.

    B checks A's running containers with B's own rendering rules. When the
    two revisions render a release or the gateway differently, that check
    would report A as changed, so the start is refused up front.
    """
    compose = copy.deepcopy(plans["release"])
    plan = compose["x-depositar-plan"]
    if peer.catalog is not None:
        embedding = peer.catalog.context.get("sealed_embedding")
        if embedding is not None:
            plan["embedding"] = embedding
    # Preserve the sealed layout of releases created before the notice mount.
    if "site_notice" not in peer.compose["x-depositar-plan"] and plan.pop(
        "site_notice", False
    ):
        compose["services"]["web"]["volumes"].remove(
            composition.notice_mount(config.state_root)
        )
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
        == private_io.canonical(peer.gateway_compose)
        and bindings.compatible_public_entry(
            config,
            (peer.compose["x-depositar-plan"].get("native_public"), complete),
            (
                compose["x-depositar-plan"].get("native_public"),
                bindings.public_entry_receipt(config),
            ),
        ),
        "release_peer_profile_incompatible",
    )


def load(
    config,
    store,
    docker,
    pointer,
    *,
    identity,
    source_plan,
    render,
    catalogs=None,
):
    """Return routed release A for new release B, or None.

    ``pointer`` is the caller's read_pointer result. None when nothing is
    routed, or when B is itself the routed release; both keep the existing
    single-release rules. Without ``catalogs`` B must use A's catalog.
    ``render(revision, plan=None)`` returns B's renderer output for a
    revision, with another catalog's plan when given.
    """
    if pointer is None or pointer["release_project"] == identity["project"]:
        return None
    _require(
        catalogs is not None
        or pointer["bundle_id"] == identity["bundle_id"]
        and pointer["manifest_sha256"] == identity["manifest_sha256"],
        "release_peer_catalog_not_shared",
    )
    gateway_compose, prepared, routed = _gateway(store, pointer)
    return _peer(
        config,
        store,
        docker,
        pointer,
        (gateway_compose, prepared),
        routed,
        source_plan=source_plan,
        render=render,
        catalogs=catalogs,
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
    catalogs=None,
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
    return _peer(
        config,
        store,
        docker,
        release,
        (gateway_compose, prepared),
        routed,
        source_plan=source_plan,
        render=render,
        catalogs=catalogs,
    )


def _peer(
    config,
    store,
    docker,
    pointer,
    gateway,
    routed,
    *,
    source_plan,
    render,
    catalogs=None,
):
    """Build the peer from its release records and gateway binding.

    ``pointer`` supplies its project and revision; ``routed`` is its
    recorded routed proof, or None for a release without a gateway.
    """
    records = _release(store, pointer)
    complete = records["complete.json"]
    gateway_compose, prepared = gateway
    gateway_proof = prepared.get("gateway_image_proof")
    _require(
        prepared.get("release_project") == pointer["release_project"]
        and prepared.get("release_complete_sha256")
        == execution.digest_record(complete)
        and prepared.get("release_lease_sha256")
        == client_lease.lease_digest(records["lease.json"]),
        "release_peer_records_invalid",
    )
    catalog = (
        None if catalogs is None else catalogs(records["lease.json"], complete)
    )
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
        catalog=catalog,
    )
    plans = (
        render(pointer["revision"])
        if catalog is None
        else render(pointer["revision"], catalog.context["plan"])
    )
    _require_profile(config, peer, plans, authority, complete)
    return peer
