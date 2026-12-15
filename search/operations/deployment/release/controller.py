"""Start a source-bound private CPU website against existing sealed services.

The lifecycle owns the product lock; this facade also holds the catalog lock.
The product session store may pull its pinned image on first start.
A partial release Compose start remains quarantined for explicit repair.
Start/reuse performs full functional acceptance. Gateway preparation rechecks
completed authority and runtime without another start or model acceptance.
"""

from __future__ import annotations

from contextlib import ExitStack
import copy
from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from typing import Callable

from search.operations.catalog import client_lease, execution, policy, query
from search.operations.config import ProductConfig
from search.operations.deployment import (
    composition,
    credentials,
    inference,
    inference_runtime,
    session_store,
)
from search.operations.deployment.gateway import bindings
from search.operations.deployment.images import authority as image_evidence
from search.operations.deployment.images import build as image_build
from search.operations.deployment.release import (
    peer as release_peer,
    probe as release_probe,
    runtime as release_runtime,
)
from search.operations.deployment import runtime_docker, source_bundle
from search import eligibility
from search.operations.shared import (
    container_logging,
    network_pool,
    private_io,
)
from search.operations.shared import phase_timer
from search.operations.shared import release_diagnostics as diagnostics
from search.operations.state import StateStore
from search.web import site_notice


SLOT = re.compile(r"release-[0-9a-f]{12}-[0-9a-f]{12}\Z")
FILES = {"started.json", "compose.json", "lease.json", "complete.json"}
PROOF_FIELDS = {"container_ids", "network_ids", "start_identity_sha256"}
# Leave at least a normal Docker command window before starting a new slot.
MIN_START_SECONDS = 30
# Client record fields the leased catalog and GPU checks take by name.
CLIENT_ARGUMENTS = (
    "catalog_identity",
    "release_compose",
    "image_proof",
    "image_environment",
    "api_container",
)


class ReleaseError(ValueError):
    """Fixed operator errors without raw commands, inspect rows or secrets."""

    def __init__(self, *args, acceptance=None):
        super().__init__(*args)
        if acceptance is not None:
            self.__dict__.update(diagnostics.fields(acceptance))


def _same(actual, expected, code="release_authority_changed"):
    if private_io.canonical(actual) != private_io.canonical(expected):
        raise ReleaseError(code)


@phase_timer.timed("release_images")
def _images(docker, source_plan, authority):
    images = {}
    for role in ("web", "conversation-api"):
        proof = authority["images"][role]
        image = docker.inspect(proof["image_id"])
        for inspected in (
            image,
            docker.inspect(image_build.TAGS[role] + source_plan["revision"]),
        ):
            _same(
                source_bundle.validate_built_image(
                    source_plan, role, proof["image_id"], inspected
                ),
                proof,
                "release_source_image_changed",
            )
        images[role] = image
    return images


def _sealed_inference(stack, config, store, compose, identity):
    parent = config.state_root / "inference"
    parent_fd = private_io.open_directory(parent)
    stack.callback(os.close, parent_fd)
    names = set(os.listdir(parent_fd))
    if len(names) > inference.MAX_SLOTS or any(
        inference.SLOT.fullmatch(name) is None for name in names
    ):
        raise ReleaseError("release_inference_inventory_changed")
    name = compose["name"].removeprefix("depositar-ai-")
    descriptor = private_io.open_child_directory(parent_fd, name)
    stack.callback(os.close, descriptor)
    complete, compose, identity = inference._completed_slot(
        descriptor, identity, compose
    )

    def verify(proof):
        if set(os.listdir(descriptor)) != {
            "started.json",
            "compose.json",
            "complete.json",
        }:
            raise ReleaseError("release_inference_incomplete")
        _same(image_build._record(descriptor, "started.json"), identity)
        _same(image_build._record(descriptor, "compose.json"), compose)
        expected = {
            **identity,
            "status": "runtime_running",
            **{key: proof[key] for key in PROOF_FIELDS},
            "runtime_verified": True,
            "models_verified": True,
            "gpu_ownership_snapshot_verified": True,
            "model_warmup_verified": False,
            "website_started": False,
        }
        _same(complete, expected, "release_inference_receipt_changed")
        _same(image_build._record(descriptor, "complete.json"), complete)
        _same(store.read("inference-candidate.json"), complete)
        private_io.verify_directory(parent_fd, parent)
        private_io.verify_directory(descriptor, parent / name)

    # The initial check authenticates the receipt; a current runtime proof is
    # still mandatory before any query connection or Compose mutation.
    verify(complete)
    return compose, identity, verify


class _Host:
    def __init__(
        self,
        docker,
        context,
        catalog_authority,
        catalog_images,
        catalog_inspections,
        inference_compose,
        inference_images,
        verify_inference,
        compose,
        images,
        image_proof,
        *,
        peer=None,
    ):
        self.docker, self.context = docker, context
        # The other release running beside this one, or None. It is routed
        # while this one starts and standby after a switch; it uses this
        # catalog or, with ``peer.catalog``, its own.
        self.peer = peer
        # The peer catalog's (proof, containers, network) from the last
        # snapshot, for its query authority check.
        self.peer_catalog = None
        self.authority, self.catalog_images = catalog_authority, catalog_images
        self.catalog_inspections = catalog_inspections
        self.inference_compose, self.inference_images = (
            inference_compose,
            inference_images,
        )
        self.verify_inference = verify_inference
        self.session_project = session_store.release_project(compose)
        self.compose, self.images, self.image_proof = (
            compose,
            images,
            image_proof,
        )
        self.lease = None
        self.last = None

    def _expected_projects(self, clients):
        """Each Compose project to read, with its exact network names."""
        catalog = self.context["plan"]["project"]
        expected = {
            catalog: {catalog + "_search_backend"},
            self.inference_compose["name"]: {
                item["name"]
                for item in self.inference_compose["networks"].values()
            },
        }
        if clients:
            expected[self.compose["name"]] = {
                self.compose["networks"]["website"]["name"]
            }
        if self.session_project is not None and (
            clients or self.peer is not None
        ):
            expected[self.session_project] = {
                session_store.network_name(self.session_project)
            }
        if self.peer is not None:
            expected[self.peer.project] = {self.peer.website}
            if self.peer.routed:
                expected[composition.GATEWAY_PROJECT] = (
                    self.peer.gateway_networks
                )
            if self.peer.catalog is not None:
                expected[self.peer.catalog.project] = {
                    self.peer.catalog.network
                }
        return expected

    def _inventory(self, expected):
        # One bulk read for every project keeps each snapshot at four calls.
        project = self.session_project
        found = runtime_docker.project_inventories(
            self.docker,
            list(expected),
            exact_networks=(
                {project: next(iter(expected[project]))}
                if project in expected
                else {}
            ),
        )
        catalog_counts = {
            self.context["plan"]["project"]: len(
                self.context["compose"]["services"]
            )
        }
        if self.peer is not None and self.peer.catalog is not None:
            catalog_counts[self.peer.catalog.project] = len(
                self.peer.catalog.context["compose"]["services"]
            )
        for project, (ids, names) in found.items():
            if project == self.session_project:
                if len(ids) != 1 or names != expected[project]:
                    raise ReleaseError("release_session_store_unverified")
            elif project == composition.GATEWAY_PROJECT:
                if ids != [self.peer.gateway_id] or names != expected[project]:
                    raise ReleaseError("release_peer_gateway_changed")
            elif (
                len(ids) != catalog_counts.get(project, 3)
                or names != expected[project]
            ):
                raise ReleaseError("release_runtime_inventory_changed")
        return {project: set(ids) for project, (ids, _names) in found.items()}

    def collect(self, *, clients):
        expected = self._expected_projects(clients)
        inventories = self._inventory(expected)
        all_ids = [value for ids in inventories.values() for value in ids]
        if len(set(all_ids)) != len(all_ids):
            raise ReleaseError("release_runtime_identity_collision")
        rows = image_build._json(
            self.docker.call(["inspect", *sorted(all_ids)])
        )
        if (
            type(rows) is not list
            or len(rows) != len(all_ids)
            or any(type(row) is not dict for row in rows)
            or {row.get("Id") for row in rows} != set(all_ids)
        ):
            raise ReleaseError("release_runtime_snapshot_invalid")
        names = sorted(set().union(*expected.values()))
        networks = image_build._json(
            self.docker.call(["network", "inspect", *names])
        )
        if (
            type(networks) is not list
            or len(networks) != len(names)
            or any(type(row) is not dict for row in networks)
            or {row.get("Name") for row in networks} != set(names)
        ):
            raise ReleaseError("release_network_snapshot_invalid")
        groups = {
            project: [row for row in rows if row["Id"] in ids]
            for project, ids in inventories.items()
        }
        if self.peer is not None and self.peer.routed:
            # As in activation, the gateway is checked with its release.
            groups[self.peer.project] += groups.pop(
                composition.GATEWAY_PROJECT
            )
        return groups, {row["Name"]: row for row in networks}

    def _peer_networks(self):
        if self.peer is None:
            return set()
        names = {self.peer.website}
        if self.peer.routed:
            names.update(self.peer.gateway_networks)
        if self.peer.catalog is not None:
            names.add(self.peer.catalog.network)
        return names

    def _member(self, groups, catalog_network):
        """This release's registered client record, from one snapshot."""
        api = [
            row
            for row in groups[self.compose["name"]]
            if row["Id"] == self.lease["api_container_id"]
        ]
        if len(api) != 1:
            raise ReleaseError("release_api_identity_changed")
        return {
            "lease": self.lease,
            "catalog_identity": self.authority["catalog_identity"],
            "release_compose": self.compose,
            "image_proof": self.image_proof,
            "image_environment": self.images["conversation-api"]["Config"][
                "Env"
            ],
            "api_container": api[0],
            "catalog_network": catalog_network,
        }

    def _beside_peer(self, groups, networks, catalog, gpu, gpu_networks):
        """Validate both releases' clients together.

        The shared client checks run first, so a fault in this release or an
        extra client keeps its own code; only then is A held to its recorded
        proof. A peer with its own catalog is A's single client there; this
        release's catalog then holds this release alone, or no client before
        it starts.
        """
        catalog_network = networks[
            self.context["plan"]["project"] + "_search_backend"
        ]
        own = self.peer.catalog
        peer_network = (
            catalog_network if own is None else networks[own.network]
        )
        peer_rows = groups[self.peer.project]
        try:
            peer_member = self.peer.member(
                peer_rows, self.authority["catalog_identity"], peer_network
            )
        except release_peer.PeerError as error:
            raise ReleaseError(error.args[0]) from None
        clients = [peer_member]
        if self.lease is not None:
            clients.append(self._member(groups, catalog_network))
        members = clients if own is None else clients[1:]
        if members:
            selected = members[-1]
            leased = client_lease.validate_leased_runtime(
                self.context["plan"],
                self.context["compose"],
                self.catalog_images,
                catalog,
                catalog_network,
                selected["lease"],
                core_image_inspections=self.catalog_inspections,
                shared_clients=clients,
                **{key: selected[key] for key in CLIENT_ARGUMENTS},
            )
            catalog_proof = {
                "container_ids": leased["catalog_container_ids"],
                "network_id": leased["catalog_network_id"],
            }
        else:
            catalog_proof = self._baseline_catalog(catalog, catalog_network)
        if own is not None:
            self.peer_catalog = self._peer_catalog(
                groups[own.project], peer_network, peer_member, clients
            )
        gpu_proof = inference_runtime.validate_shared_runtime(
            self.inference_compose,
            self.inference_images,
            gpu,
            gpu_networks,
            clients,
        )
        try:
            self.peer.validate(peer_rows, networks, clients, peer_member)
        except release_peer.PeerError as error:
            raise ReleaseError(error.args[0]) from None
        release_proof = None
        if self.lease is not None:
            own = {
                name: networks[name]
                for name in sorted(set(networks) - self._peer_networks())
            }
            release_proof = self._validate_release(
                groups[self.compose["name"]],
                own,
                catalog_network,
                shared_clients=clients,
            )
        return catalog_proof, gpu_proof, release_proof

    def _baseline_catalog(self, catalog, catalog_network):
        """This catalog with no client: exactly its own core peers."""
        for row in catalog:
            role = row["Config"]["Labels"]["com.docker.compose.service"]
            for key in ("Cmd", "Entrypoint"):
                _same(
                    row["Config"].get(key),
                    self.catalog_inspections[role]["Config"].get(key),
                )
        return policy.validate_runtime(
            self.context["plan"],
            self.context["compose"],
            self.catalog_images,
            catalog,
            catalog_network,
        )

    def _peer_catalog(self, rows, network, member, clients):
        """The peer's own catalog, with the peer as its one client.

        :return: ``(proof, containers, network)`` from this snapshot.
        """
        own = self.peer.catalog
        try:
            own.recheck()
        except release_peer.PeerError as error:
            raise ReleaseError(error.args[0]) from None
        execution.validate_storage_mounts(
            execution.require_storage(own.context), rows, context=own.context
        )
        leased = client_lease.validate_leased_runtime(
            own.context["plan"],
            own.context["compose"],
            own.images,
            rows,
            network,
            member["lease"],
            core_image_inspections=own.inspections,
            shared_clients=clients,
            **{key: member[key] for key in CLIENT_ARGUMENTS},
        )
        proof = {
            "container_ids": leased["catalog_container_ids"],
            "network_id": leased["catalog_network_id"],
        }
        _same(
            proof,
            {
                key: own.authority["runtime"][key]
                for key in ("container_ids", "network_id")
            },
            "release_peer_catalog_changed",
        )
        return proof, rows, network

    def verify_peer_authority(self, *, deadline=None):
        """Check the peer's own catalog as this catalog is checked.

        The live query check reads the peer catalog through a full host
        snapshot. Nothing happens for a peer on this release's catalog,
        which ``query.verify_authority`` already covers.
        """
        own = None if self.peer is None else self.peer.catalog
        if own is None:
            return

        def observe(_context):
            self.observe()
            return self.peer_catalog

        options = {} if deadline is None else {"deadline": deadline}
        _same(
            query.verify_authority(
                own.context, observe_runtime=observe, **options
            ),
            own.authority,
            "release_peer_catalog_changed",
        )

    @phase_timer.timed("release_runtime_snapshot")
    def observe(self, _context=None, *, snapshot=None):
        self.peer_catalog = None
        storage_proof = execution.require_storage(self.context)
        groups, networks = snapshot or self.collect(
            clients=self.lease is not None
        )
        if self.session_project in groups:
            self._verify_session_store(groups, networks)
        catalog = groups[self.context["plan"]["project"]]
        execution.validate_storage_mounts(
            storage_proof, catalog, context=self.context
        )
        catalog_network = networks[
            self.context["plan"]["project"] + "_search_backend"
        ]
        gpu = groups[self.inference_compose["name"]]
        gpu_networks = [
            networks[entry["name"]]
            for entry in self.inference_compose["networks"].values()
        ]
        if self.peer is not None:
            catalog_proof, gpu_proof, release_proof = self._beside_peer(
                groups, networks, catalog, gpu, gpu_networks
            )
        elif self.lease is None:
            catalog_proof = self._baseline_catalog(catalog, catalog_network)
            gpu_proof = inference_runtime.validate_runtime(
                self.inference_compose,
                self.inference_images,
                gpu,
                gpu_networks,
            )
            release_proof = None
        else:
            clients = groups[self.compose["name"]]
            member = self._member(groups, catalog_network)
            arguments = {key: member[key] for key in CLIENT_ARGUMENTS}
            leased = client_lease.validate_leased_runtime(
                self.context["plan"],
                self.context["compose"],
                self.catalog_images,
                catalog,
                catalog_network,
                self.lease,
                core_image_inspections=self.catalog_inspections,
                **arguments,
            )
            catalog_proof = {
                "container_ids": leased["catalog_container_ids"],
                "network_id": leased["catalog_network_id"],
            }
            gpu_proof = inference_runtime.validate_leased_runtime(
                self.inference_compose,
                self.inference_images,
                gpu,
                gpu_networks,
                self.lease,
                catalog_network=catalog_network,
                **arguments,
            )
            release_proof = self._validate_release(
                clients, networks, catalog_network
            )
        _same(
            catalog_proof,
            {
                key: self.authority["runtime"][key]
                for key in ("container_ids", "network_id")
            },
            "release_catalog_runtime_changed",
        )
        self.verify_inference(gpu_proof)
        self.last = (gpu_proof, release_proof)
        return catalog_proof, catalog, catalog_network

    def verify_gpu_ownership(self, config, runner):
        binds = release_runtime.trace_bind_proofs(self.compose, self.last[1])
        if self.peer is not None:
            binds += release_runtime.trace_bind_proofs(
                self.peer.compose, self.peer.release_proof
            )
        inference._gpu(
            config,
            inference_runtime.ownership_proofs(
                self.inference_compose, self.last[0], self.inference_images
            ),
            runner,
            trace_binds=binds,
        )

    def _verify_session_store(self, groups, networks):
        projects = [self.compose["name"]]
        if self.peer is not None:
            projects.append(self.peer.project)
        webs = [
            row
            for project in projects
            for row in groups.get(project, ())
            if row["Config"]["Labels"]["com.docker.compose.service"] == "web"
        ]
        session_store.verify(
            self.compose,
            groups[self.session_project],
            networks[session_store.network_name(self.session_project)],
            webs,
            allow_legacy_logging=True,
        )

    def _validate_release(
        self, clients, networks, catalog_network, *, shared_clients=None
    ):
        return release_runtime.validate_runtime(
            self.compose,
            self.images,
            clients,
            list(networks.values()),
            self.lease,
            catalog_identity=self.authority["catalog_identity"],
            image_proof=self.image_proof,
            image_environment=self.images["conversation-api"]["Config"]["Env"],
            catalog_network=catalog_network,
            shared_clients=shared_clients,
        )

    def make_lease(self, snapshot):
        groups, networks = snapshot
        clients = groups[self.compose["name"]]
        api = [
            row
            for row in clients
            if row.get("Config", {})
            .get("Labels", {})
            .get("com.docker.compose.service")
            == "conversation-api"
        ]
        if len(api) != 1:
            raise ReleaseError("release_api_identity_changed")
        return {
            **self.authority["catalog_identity"],
            "lease_schema": 1,
            "phase": "private_clients",
            "release_project": self.compose["name"],
            "release_compose_sha256": execution.digest_record(self.compose),
            "revision": self.image_proof["revision"],
            "source_sha256": self.image_proof["source_sha256"],
            "api_container_id": api[0]["Id"],
            "api_image_id": self.image_proof["image_id"],
            "network_ids": {
                name: row["Id"]
                for name, row in networks.items()
                if name not in self._peer_networks()
            },
        }


def start_private_release(
    config,
    store,
    source_revision,
    catalog_plan,
    *,
    repo_root,
    source_runner=None,
    docker_runner=None,
    catalog_runner=None,
    gpu_runner=None,
):
    """
    Start exactly three CPU services or freshly verify completed private reuse.
    """
    return _run(
        _start,
        config,
        store,
        source_revision,
        catalog_plan,
        repo_root=repo_root,
        source_runner=source_runner,
        docker_runner=docker_runner,
        catalog_runner=catalog_runner,
        gpu_runner=gpu_runner,
    )


@phase_timer.timed("release_verification")
def verify_completed_private_release(
    config,
    store,
    source_revision,
    catalog_plan,
    *,
    repo_root,
    source_runner=None,
    docker_runner=None,
    catalog_runner=None,
    gpu_runner=None,
):
    """
    Recheck a completed release without starting services or model acceptance.

    The returned completion contains the original successful ML acceptance.
    This call freshly verifies its source, images, model files, query authority
    and leased runtime, including the existing denied query-write checks. It
    never creates a release, repairs state or repeats model/HTTP acceptance.
    """
    return _run(
        _verify_completed,
        config,
        store,
        source_revision,
        catalog_plan,
        repo_root=repo_root,
        source_runner=source_runner,
        docker_runner=docker_runner,
        catalog_runner=catalog_runner,
        gpu_runner=gpu_runner,
    )


def _run(
    operation,
    config,
    store,
    source_revision,
    catalog_plan,
    *,
    repo_root,
    source_runner,
    docker_runner,
    catalog_runner,
    gpu_runner,
):
    try:
        if (
            not isinstance(config, ProductConfig)
            or not isinstance(store, StateStore)
            or store.root != config.state_root
            or os.geteuid() == 0
        ):
            raise ReleaseError("release_product_state_invalid")
        repo_root = Path(repo_root)
        inference._source_revision(repo_root, source_revision, source_runner)
        context = execution.load_context(
            config, catalog_plan, repo_root=repo_root, runner=catalog_runner
        )
        with execution.operation_lock(context):
            return operation(
                config,
                store,
                source_revision,
                context,
                repo_root,
                source_runner,
                docker_runner,
                gpu_runner,
            )
    except (ReleaseError, network_pool.NetworkPoolError):
        raise
    except session_store.SessionStoreError as error:
        if str(error) == session_store.PROJECT_COLLISION:
            raise ReleaseError("release_session_project_collision") from None
        raise ReleaseError(*error.args) from None
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RecursionError,
        OverflowError,
        subprocess.SubprocessError,
    ):
        raise ReleaseError("release_verification_failed") from None


@dataclass(frozen=True)
class _ReleaseInputs:
    host: _Host
    identity: dict
    authority: dict
    key: dict
    verify_client: Callable[[], None]
    refresh: Callable[[], None]
    model_file_identity_sha256: str | None = None


@phase_timer.timed("release_inputs")
def _runtime_inputs(
    stack,
    config,
    store,
    revision,
    context,
    repo,
    source_runner,
    docker_runner,
    deadline,
    *,
    model_file_identity=None,
    peer_locks=None,
):
    authority = query.read_authority(context)
    key = credentials.read_api_key_authority(config, store)
    source_plan = source_bundle.committed_source_plan(
        repo, revision, runner=source_runner
    )
    image_authority = image_evidence.read_completed_images(
        config, store, source_plan
    )
    inference_plan = composition._inference(
        config,
        revision,
        os.geteuid(),
        os.getegid(),
        inference_source_sha256=source_plan["services"]["reranker"][
            "source_sha256"
        ],
    )
    gpu_authority = inference._authority(
        config, store, source_plan, inference_plan
    )
    # All acquired model/ancestry/client handles must exit successfully before
    # publication; no success survives a failed final FD/path verification.
    # The shared-candidate observer may reuse a prior deep verification only
    # while file identities AND the sealed resident GPU instance remain fixed.
    # Startup checks fixed pins against a complete sealed generation or hashes
    # legacy model files.
    model_context = (
        inference._verified_models(
            config, deadline=deadline, include_embedding=True
        )
        if model_file_identity is None
        else inference._resident_models(
            config,
            model_file_identity,
            deadline=deadline,
            include_embedding=True,
        )
    )
    models, verify_models = stack.enter_context(model_context)
    client = Path(
        stack.enter_context(
            tempfile.TemporaryDirectory(prefix="depositar-release-client-")
        )
    )
    client_fd = private_io.open_directory(client)
    stack.callback(os.close, client_fd)

    def verify_client():
        if os.listdir(client_fd):
            raise ReleaseError("release_client_configuration_changed")
        private_io.verify_directory(client_fd, client)

    verify_client()
    docker = runtime_docker.Docker(
        client,
        docker_runner,
        deadline=deadline,
        max_commands=128,
        verify_client=verify_client,
    )
    if (
        image_build._json(
            docker.call(["info", "--format", "{{json .OSType}}"])
        )
        != "linux"
    ):
        raise ReleaseError("release_daemon_unsupported")
    gpu_images = inference._images(docker, source_plan, gpu_authority)
    images = _images(docker, source_plan, image_authority)
    catalog_images = execution.load_images(context)
    catalog_inspections = {
        role: docker.inspect(proof["image_id"])
        for role, proof in catalog_images.items()
    }
    images["filtered-embedding"] = catalog_inspections["ollama-embedding"]

    def render(revision, plan=None):
        plan = context["plan"] if plan is None else plan
        return composition.render_composition(
            config,
            plan,
            composition.QueryBindingPaths.for_catalog(config, plan),
            revision,
            uid=os.geteuid(),
            gid=os.getegid(),
            inference_source_sha256=source_plan["services"]["reranker"][
                "source_sha256"
            ],
        )

    plans = render(revision)
    gpu_compose, compose = (
        copy.deepcopy(plans["inference"]),
        copy.deepcopy(plans["release"]),
    )
    for role, image in gpu_images.items():
        gpu_compose["services"][role]["image"] = image["Id"]
    for role, image in images.items():
        compose["services"][role]["image"] = image["Id"]
        if role != "filtered-embedding":
            proof = image_authority["images"][role]
            compose["services"][role]["labels"] = {
                "org.opencontainers.image.revision": revision,
                "io.depositar.ai.source.revision": revision,
                "io.depositar.ai.source.service": role,
                "io.depositar.ai.source.sha256": proof["source_sha256"],
            }
    if b"$" in private_io.canonical(compose):
        raise ReleaseError("release_compose_interpolation_forbidden")
    gpu_identity = inference._runtime_identity(
        gpu_compose,
        {role: models[role] for role in ("api", "reranker")},
        gpu_authority,
        gpu_images,
    )
    gpu_compose, _, verify_inference = _sealed_inference(
        stack, config, store, gpu_compose, gpu_identity
    )
    identity = {
        "schema_version": 1,
        "revision": revision,
        "project": compose["name"],
        "bundle_id": context["bundle"].bundle_id,
        "manifest_sha256": context["plan"]["manifest_sha256"],
        "compose_sha256": execution.digest_record(compose),
        "query_authority_sha256": execution.digest_record(authority),
        "api_key_authority_sha256": execution.digest_record(key),
        "source_manifest_sha256": image_authority["source_manifest_sha256"],
        "model_manifest_sha256": execution.digest_record(models),
        "image_ids": {role: image["Id"] for role, image in images.items()},
        "image_config_sha256": {
            role: execution.digest_record(image["Config"])
            for role, image in images.items()
        },
        "active_changed": False,
        **bindings.public_entry_receipt(config),
    }
    pointer = _peer_step(release_peer.read_pointer, store)
    _peer_step(release_peer.require_standby_free, store, compose["name"])
    peer = _peer_step(
        release_peer.load,
        config,
        store,
        docker,
        pointer,
        identity=identity,
        source_plan=source_plan,
        render=render,
        catalogs=release_peer.catalogs(
            config,
            stack if peer_locks is None else peer_locks,
            docker,
            context,
        ),
    )
    host = _Host(
        docker,
        context,
        authority,
        catalog_images,
        catalog_inspections,
        gpu_compose,
        gpu_images,
        verify_inference,
        compose,
        images,
        image_authority["images"]["conversation-api"],
        peer=peer,
    )

    @phase_timer.timed("release_authority_recheck")
    def authority_check():
        verify_models()
        inference._source_revision(repo, revision, source_runner)
        _same(
            _peer_step(release_peer.read_pointer, store),
            pointer,
            "release_peer_pointer_changed",
        )
        _same(query.read_authority(context), authority)
        _same(credentials.read_api_key_authority(config, store), key)
        _same(
            image_evidence.read_completed_images(config, store, source_plan),
            image_authority,
        )
        _same(execution.load_images(context), catalog_images)
        _same(
            inference._refresh_authority(
                config, store, source_plan, gpu_authority
            ),
            gpu_authority,
        )
        _same(
            inference._images(docker, source_plan, gpu_authority), gpu_images
        )
        _same(
            _images(docker, source_plan, image_authority),
            {role: images[role] for role in ("web", "conversation-api")},
        )

    return _ReleaseInputs(
        host,
        identity,
        authority,
        key,
        verify_client,
        authority_check,
        getattr(verify_models, "file_identity_sha256", None),
    )


def _peer_step(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except release_peer.PeerError as error:
        raise ReleaseError(error.args[0]) from None


def _release_slots(parent_fd):
    names = set(os.listdir(parent_fd))
    if (
        any(SLOT.fullmatch(value) is None for value in names)
        or len(names) > inference.MAX_SLOTS
    ):
        raise ReleaseError("release_unknown_state")
    return names


def _load_completed(slot_fd, inputs):
    if set(os.listdir(slot_fd)) != FILES:
        raise ReleaseError("release_partial_state_recovery_required")
    sealed = image_build._record(slot_fd, "compose.json")
    expected = copy.deepcopy(inputs.host.compose)
    container_logging.preserve_legacy_logging(expected, sealed)
    _same(sealed, expected)
    digest = execution.digest_record(sealed)
    _same(
        image_build._record(slot_fd, "started.json"),
        {**inputs.identity, "compose_sha256": digest},
    )
    inputs.host.compose = sealed
    inputs.identity["compose_sha256"] = digest
    inputs.host.lease = image_build._record(slot_fd, "lease.json")
    return image_build._record(slot_fd, "complete.json")


def _require_operation_time(deadline, *, reserve=0):
    if deadline - time.monotonic() <= reserve:
        raise ReleaseError("release_operation_deadline")


def _verify_catalogs(context, inputs, deadline, *, reserve=0):
    host = inputs.host
    try:
        _require_operation_time(deadline, reserve=reserve)
        _same(
            query.verify_authority(
                context, observe_runtime=host.observe, deadline=deadline
            ),
            inputs.authority,
        )
        _require_operation_time(deadline, reserve=reserve)
        host.verify_peer_authority(deadline=deadline)
    except ValueError:
        _require_operation_time(deadline)
        raise
    _require_operation_time(deadline, reserve=reserve)


@phase_timer.timed("release_runtime")
def _verify_runtime(
    config, context, inputs, gpu_runner, deadline, *, reserve=0
):
    _verify_catalogs(context, inputs, deadline, reserve=reserve)
    inputs.host.verify_gpu_ownership(config, gpu_runner)


def _completed_receipt(identity, proof):
    return {
        **identity,
        "status": "private_release_running",
        **proof,
        "runtime_verified": True,
        "models_verified": True,
        "query_permissions_verified": True,
        "gpu_ownership_snapshot_verified": True,
        "model_warmup_verified": True,
        "readiness_verified": True,
        "two_turn_search_verified": True,
        "session_reset_verified": True,
        "search_quality_verified": False,
        "gateway_verified": False,
        "ports_published": False,
    }


@phase_timer.timed("release_final_authority")
def _final_authority(
    config, store, revision, context, repo, source_runner, inputs, deadline
):
    # Model, ancestry and Docker client handles must have exited before this
    # fence.
    _same(query.read_authority(context), inputs.authority)
    _same(credentials.read_api_key_authority(config, store), inputs.key)
    inference._source_revision(repo, revision, source_runner)
    _require_operation_time(deadline)
    store._check_directory()


def _verify_records(config, parent_fd, slot_fd, name, inputs, expected_files):
    parent = config.state_root / "releases"
    private_io.verify_directory(parent_fd, parent)
    private_io.verify_directory(slot_fd, parent / name)
    _same(image_build._record(slot_fd, "started.json"), inputs.identity)
    _same(image_build._record(slot_fd, "compose.json"), inputs.host.compose)
    _same(image_build._record(slot_fd, "lease.json"), inputs.host.lease)
    if set(os.listdir(slot_fd)) != expected_files:
        raise ReleaseError("release_state_inventory_changed")


def _verify_completed(
    config,
    store,
    revision,
    context,
    repo,
    source_runner,
    docker_runner,
    gpu_runner,
):
    deadline = time.monotonic() + runtime_docker.TOTAL_SECONDS
    with ExitStack() as stack:
        inputs = _runtime_inputs(
            stack,
            config,
            store,
            revision,
            context,
            repo,
            source_runner,
            docker_runner,
            deadline,
        )
        host = inputs.host
        name = host.compose["name"].removeprefix("depositar-ai-")
        # Missing or partial releases are never repaired or started by this
        # path.
        parent_fd = private_io.open_child_directory(store.fd, "releases")
        slot_fd = None
        try:
            if name not in _release_slots(parent_fd):
                raise ReleaseError("release_completed_required")
            slot_fd = private_io.open_child_directory(parent_fd, name)
            completed = _load_completed(slot_fd, inputs)
            _verify_runtime(config, context, inputs, gpu_runner, deadline)
            proof = host.last[1]
            result = _completed_receipt(inputs.identity, proof)
            _same(completed, result, "release_completed_runtime_changed")
            _same(store.read("release-candidate.json"), result)
            _verify_runtime(config, context, inputs, gpu_runner, deadline)
            _same(
                host.last[1],
                proof,
                "release_runtime_changed_during_verification",
            )
            inputs.refresh()
            host.observe()
            _same(
                host.last[1],
                proof,
                "release_runtime_changed_during_verification",
            )
            inputs.verify_client()
            stack.close()
            _final_authority(
                config,
                store,
                revision,
                context,
                repo,
                source_runner,
                inputs,
                deadline,
            )
            _verify_records(config, parent_fd, slot_fd, name, inputs, FILES)
            _same(image_build._record(slot_fd, "complete.json"), result)
            _same(store.read("release-candidate.json"), result)
            return {**result, "runtime_reused": True}
        finally:
            if slot_fd is not None:
                os.close(slot_fd)
            os.close(parent_fd)


def _require_no_runtime(docker, compose):
    if any(runtime_docker.project_inventory(docker, compose["name"])):
        raise ReleaseError("release_existing_runtime_not_adopted")


def _require_fresh_start(store, docker, compose, slot_count):
    if slot_count >= inference.MAX_SLOTS:
        raise ReleaseError("release_retention_limit")
    try:
        prior = store.read("release-candidate.json")
    except FileNotFoundError:
        prior = None
    if type(prior) is dict and prior.get("project") == compose["name"]:
        raise ReleaseError("release_partial_state_recovery_required")
    _require_no_runtime(docker, compose)


def _start_services(
    config, inputs, parent_fd, slot_fd, name, gpu_runner, deadline
):
    host, identity = inputs.host, inputs.identity
    docker, compose = host.docker, host.compose
    parent = config.state_root / "releases"
    for filename, value in (
        ("started.json", identity),
        ("compose.json", compose),
    ):
        private_io.write_json(
            slot_fd,
            filename,
            value,
            max_bytes=image_build.MAX_RECORD_BYTES,
        )
    prefix = [
        "compose",
        "--env-file",
        "/dev/null",
        "--project-directory",
        str(parent / name),
        "--project-name",
        compose["name"],
        "--file",
        str(parent / name / "compose.json"),
    ]
    docker.call([*prefix, "config", "--quiet"])
    _same(image_build._record(slot_fd, "started.json"), identity)
    _same(image_build._record(slot_fd, "compose.json"), compose)
    host.observe()
    host.verify_gpu_ownership(config, gpu_runner)
    _require_no_runtime(docker, compose)
    private_io.verify_directory(parent_fd, parent)
    private_io.verify_directory(slot_fd, parent / name)
    _require_operation_time(deadline, reserve=MIN_START_SECONDS)
    # Bind the directories so atomic record replacements are visible in Docker.
    for directory in (eligibility.DIRECTORY, site_notice.DIRECTORY):
        os.close(
            private_io.open_directory(
                config.state_root / directory, create=True
            )
        )
    with (
        network_pool.provision(
            docker.call,
            compose,
            reserved=network_pool.ingress_reservations(config),
        ),
        phase_timer.phase("release_compose_wait"),
    ):
        docker.call(
            [
                *prefix,
                "up",
                "--detach",
                "--no-build",
                "--pull",
                "never",
                "--wait",
                "--wait-timeout",
                "600",
                *sorted(release_runtime.SERVICES),
            ],
            timeout=660,
        )
    snapshot = host.collect(clients=True)
    host.lease = host.make_lease(snapshot)
    host.observe(snapshot=snapshot)
    private_io.write_json(
        slot_fd,
        "lease.json",
        host.lease,
        max_bytes=image_build.MAX_RECORD_BYTES,
    )


def _accept_probe(inputs, revision, proof):
    identity = inputs.identity
    try:
        probe = release_probe.verify_private_release(
            inputs.host.docker,
            proof["container_ids"],
            revision=revision,
            bundle_id=identity["bundle_id"],
            manifest_sha256=identity["manifest_sha256"],
        )
    except release_probe.ReleaseProbeError as error:
        raise ReleaseError(
            "release_acceptance_probe_failed", acceptance=vars(error)
        ) from None
    for field in (
        "model_warmup_verified",
        "readiness_verified",
        "two_turn_search_verified",
        "session_reset_verified",
    ):
        if probe.get(field) is not True:
            raise ReleaseError("release_acceptance_blocked", acceptance=probe)
    if (
        probe.get("status") != "ready"
        or probe.get("search_quality_verified") is not False
        or probe.get("gateway_verified") is not False
    ):
        raise ReleaseError("release_acceptance_invalid")


def _accept_started_release(store, inputs, revision, proof, *, reused):
    try:
        _accept_probe(inputs, revision, proof)
    except ReleaseError as error:
        if not reused:
            # This is the identity written to this slot's started.json.
            project = inputs.identity["project"]
            try:
                routed = bindings.routed_release_projects(store)
            except (
                OSError,
                ValueError,
                TypeError,
                AttributeError,
                RecursionError,
            ):
                routed = {project}
            if project not in routed:
                error.failed_release_slot = project.removeprefix(
                    "depositar-ai-"
                )
                error.failed_api = inputs.host.lease["api_container_id"]
        raise


def _recheck_after_acceptance(
    config, context, inputs, proof, gpu_runner, deadline
):
    host = inputs.host
    _verify_catalogs(context, inputs, deadline)
    _same(
        host.last[1],
        proof,
        "release_runtime_changed_during_acceptance",
    )
    host.verify_gpu_ownership(config, gpu_runner)
    inputs.refresh()
    snapshot = host.observe()
    _same(
        host.last[1],
        proof,
        "release_runtime_changed_during_acceptance",
    )
    return snapshot


def _final_live_access(context, inputs, snapshot, deadline):
    host = inputs.host
    peer = None if host.peer is None else host.peer.catalog
    try:
        if peer is not None:
            query.verify_live_access(
                peer.context,
                peer.authority,
                host.peer_catalog,
                deadline=deadline,
            )
        query.verify_live_access(
            context, inputs.authority, snapshot, deadline=deadline
        )
    except ValueError:
        _require_operation_time(deadline)
        raise
    _require_operation_time(deadline)


def _publish_completion(store, slot_fd, result):
    private_io.write_json(
        slot_fd,
        "complete.json",
        result,
        max_bytes=image_build.MAX_RECORD_BYTES,
    )
    store.write("release-candidate.json", result, replace=True)


def _start(
    config,
    store,
    revision,
    context,
    repo,
    source_runner,
    docker_runner,
    gpu_runner,
):
    deadline = time.monotonic() + runtime_docker.TOTAL_SECONDS
    # All acquired model/ancestry/client handles must exit before publication.
    with ExitStack() as peer_locks, ExitStack() as stack:
        inputs = _runtime_inputs(
            stack,
            config,
            store,
            revision,
            context,
            repo,
            source_runner,
            docker_runner,
            deadline,
            peer_locks=peer_locks,
        )
        host, identity = inputs.host, inputs.identity
        name = host.compose["name"].removeprefix("depositar-ai-")
        parent = config.state_root / "releases"
        parent_fd = (
            private_io.open_child_directory(store.fd, "releases")
            if "releases" in os.listdir(store.fd)
            else None
        )
        # These state descriptors outlive the IO/model stack below.
        slot_fd = None
        try:
            names = [] if parent_fd is None else _release_slots(parent_fd)
            reused = name in names
            if reused:
                slot_fd = private_io.open_child_directory(parent_fd, name)
                completed = _load_completed(slot_fd, inputs)
            else:
                _require_operation_time(deadline, reserve=MIN_START_SECONDS)
                _require_fresh_start(
                    store, host.docker, host.compose, len(names)
                )
            _verify_runtime(
                config,
                context,
                inputs,
                gpu_runner,
                deadline,
                reserve=0 if reused else MIN_START_SECONDS,
            )

            if not reused:
                inputs.refresh()
                _require_operation_time(deadline, reserve=MIN_START_SECONDS)
                if session_store.enabled(host.compose) and host.peer is None:
                    session_store.ensure(
                        store,
                        host.docker,
                        project=config.session_project,
                        reserved=network_pool.ingress_reservations(config),
                    )
                _require_operation_time(deadline, reserve=MIN_START_SECONDS)
                if parent_fd is None:
                    parent_fd = private_io.open_child_directory(
                        store.fd, "releases", create=True
                    )
                private_io.verify_directory(parent_fd, parent)
                slot_fd = private_io.open_child_directory(
                    parent_fd, name, create=True
                )
                _start_services(
                    config,
                    inputs,
                    parent_fd,
                    slot_fd,
                    name,
                    gpu_runner,
                    deadline,
                )
            else:
                host.observe()
            proof = host.last[1]
            result = _completed_receipt(identity, proof)
            if reused:
                _same(completed, result, "release_completed_runtime_changed")
                _same(store.read("release-candidate.json"), result)
            _accept_started_release(
                store, inputs, revision, proof, reused=reused
            )
            snapshot = _recheck_after_acceptance(
                config, context, inputs, proof, gpu_runner, deadline
            )
            inputs.verify_client()
            # Exit every model/source handle before a completion can be
            # written.
            stack.close()
            _final_authority(
                config,
                store,
                revision,
                context,
                repo,
                source_runner,
                inputs,
                deadline,
            )
            expected_files = FILES if reused else FILES - {"complete.json"}
            _verify_records(
                config, parent_fd, slot_fd, name, inputs, expected_files
            )
            _final_live_access(context, inputs, snapshot, deadline)
            if reused:
                _same(image_build._record(slot_fd, "complete.json"), result)
                _same(store.read("release-candidate.json"), result)
            else:
                _publish_completion(store, slot_fd, result)
            return {**result, "runtime_reused": reused}
        finally:
            if slot_fd is not None:
                os.close(slot_fd)
            if parent_fd is not None:
                os.close(parent_fd)
