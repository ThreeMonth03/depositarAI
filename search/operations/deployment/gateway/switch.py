"""Route the standby binding with an outage of seconds.

Run from a clean checkout at the target revision or a descendant while the
gateway routes release A. ``start-release`` started B beside A and
``prepare-gateway`` sealed B's binding in ``gateway-standby/``. While A serves,
the switch proves the catalog authority, every image, B's release and A with
its gateway exactly as A's activation recorded them, and lets Compose
validate B's gateway file. Only then does the outage start:

1. ``gateway-switch/intent.json`` records the switch;
2. A's gateway stops with a graceful drain capped at two seconds;
3. A's activation records and route move into the journal, the two binding
   directories exchange names, and A's binding gets ``previous.json``;
4. B's gateway starts with the bootstrap route; once it answers its own
   health check, its runtime is proved with A as a standby peer, and Nginx
   tests and reloads B's route.

The site serves again after step 4. The loopback search probe, a second
runtime proof and the pointer follow; the journal is then retired. A keeps
running through rollback. Any failure after step 1 leaves the journal: gateway
and release commands then refuse until ``switch-gateway --resume`` or
``--abort`` (``recovery``) routes one release again.
``stop-gateway`` stays the last resort.

Requests still in flight after the two-second drain are interrupted and
must be resent. Uninterrupted switching requires a persistent edge proxy.

The outage holds only the steps that must run while no gateway serves:
the drain, the exchange, and B's start, proof and reload. Each part is
timed as its own ``gateway_outage_*`` phase inside ``gateway_outage``.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
import copy
from enum import Enum
import hashlib
import os
from pathlib import Path
import subprocess
import time
import uuid

from search.operations.catalog import execution
from search.catalog.errors import CatalogError
from search.operations.config import ProductConfig, ProductStorageError
from search.operations.deployment import (
    composition,
    credentials,
    cutover,
    edge_tls,
    inference,
    runtime_docker,
    teardown,
)
from search.operations.deployment.gateway import (
    activation,
    bindings,
    preparation as gateway,
    probe_runtime,
    runtime as gateway_runtime,
)
from search.operations.deployment.images import build as image_build
from search.operations.lifecycle_errors import ProductLifecycleError
from search.operations.model_integrity import ModelIntegrityError
from search.operations.deployment.release import controller as release
from search.operations.deployment.release import catalog_records
from search.operations.deployment.release import peer as release_peer
from search.operations.deployment.teardown import DRAIN_SECONDS
from search.operations.shared import network_pool, phase_timer, private_io
from search.operations.state import (
    ActivationOutcomeError,
    ProductStateError,
    StateStore,
)


INGRESS = composition.GATEWAY_PROJECT + "_ingress"
SWAP_BINDING = "from"
# Pauses before each run of the health command in a started gateway: 30 s
# in all, as long as the health check's start period. Nginx answers within
# milliseconds; Docker's own first check waits a second.
READY_DELAYS = (0, 0.05, 0.1, 0.2, 0.4, 0.8, 1.6, 3.2, 6.4, 17.25)
# After the journal opens: remove 2, inventory 2, start 6, health command
# up to 10, routed snapshot 8, nginx test/test/reload 3, private probe 12,
# routed snapshot 8, authority refresh 13. Compose checks the gateway file
# before the journal. A native public listener adds one contract probe.
REMAINING_COMMANDS = 65

# Codes this module raises; a test keeps them in step with its literals.
OWN_CODES = frozenset(
    {"gateway_switch_failed"}
    | {
        "gateway_switch_" + code
        for code in (
            "authority_changed",
            "incompatible_boundary",
            "command_budget",
            "deadline",
            "disk_capacity_unverified",
            "gateway_not_removed",
            "gateway_unready",
            "http_probe_invalid",
            "journal_changed",
            "journal_open",
            "pointer_changed",
            "product_state_invalid",
            "release_changed",
            "retired_capacity",
            "route_required",
            "routed_changed",
            "runtime_changed_during_acceptance",
            "standby_changed",
            "standby_required",
        )
    }
)
# The switch reports the preparation, activation steps, search probe and
# peer checks it reuses with their own codes.
ERROR_CODES = (
    OWN_CODES
    | gateway.ERROR_CODES
    | activation.ERROR_CODES
    | release_peer.ERROR_CODES
    | {
        cutover.COMPOSE_TOO_LARGE,
        "release_peer_gateway_changed",
        "gateway_probe_runtime_failed",
        "inference_gpu_ownership_blocked",
        "inference_image_candidate_changed",
        "inference_command_failed",
        "inference_command_timeout",
    }
    | network_pool.ERROR_CODES
)


class SwitchError(ValueError):
    """Closed switch failures; an open journal never implies success."""

    def __init__(self, code, *, at=None):
        super().__init__(code)
        self.check = at


class SwitchCheck(Enum):
    CONFIGURATION = ("preflight", "product_configuration")
    SOURCE = ("preflight", "checkout_revision")
    STATE = ("preflight", "product_state")
    COMPATIBILITY = ("preflight", "shared_gateway_profile")
    PREPARATION = ("preflight", "standby_preparation")
    CATALOG = ("preflight", "catalog_context")
    AUTHORITY = ("preflight", "catalog_and_image_authority")
    BINDINGS = ("preflight", "sealed_gateway_bindings")
    GATEWAY_PLAN = ("preflight", "gateway_plan")
    RUNTIME = ("preflight", "models_and_runtime_images")
    PEER = ("preflight", "routed_release_authority")
    GATEWAY_IMAGE = ("preflight", "gateway_image")
    PUBLIC_ENTRY = ("preflight", "public_entry_contract")
    ORIGIN = ("preflight", "mtls_origin")
    HOST = ("preflight", "target_and_peer_runtime")
    GPU = ("preflight", "gpu_ownership")
    RECHECK = ("preflight", "authority_recheck")
    COMPOSE = ("preflight", "compose_config")
    NETWORK = ("preflight", "retained_networks")
    BUDGET = ("preflight", "command_budget")
    DISK = ("preflight", "disk_capacity")
    RECEIPT = ("receipt", "operation_receipt")
    INTENT = ("journal", "switch_intent")
    STOP = ("stop", "gateway_drain_and_removal")
    EXCHANGE = ("exchange", "binding_exchange")
    START = ("start", "bootstrap_compose_up")
    READY = ("ready", "gateway_healthcheck")
    PROOF = ("proof", "routed_runtime")
    ROUTE = ("route", "nginx_route_test_and_reload")
    ACCEPTANCE = ("acceptance", "search_and_runtime")
    FINISH = ("finish", "activation_completion")
    POINTER = ("finish", "active_pointer")
    RETIRE = ("finish", "journal_retirement")
    RECOVERY = ("recovery", "switch_journal_and_bindings")
    RECOVERY_GATEWAY = ("recovery", "gateway_inventory")
    RECOVERY_PROBE = ("recovery", "probe_inventory")
    RECOVERY_EPOCH = ("recovery", "activation_epoch")


@contextmanager
def check(at, *, preserve=()):
    """Keep the innermost check and expose only closed diagnostic codes."""
    try:
        yield
    except ActivationOutcomeError as error:
        cause = error.__cause__
        if getattr(error, "check", None) is None:
            error.check = getattr(cause, "check", None) or at
        raise
    except SwitchError as error:
        if error.check is None:
            error.check = at
        raise
    except (
        ProductLifecycleError,
        ProductStateError,
        ProductStorageError,
        ModelIntegrityError,
        *preserve,
    ) as error:
        if getattr(error, "check", None) is None:
            error.check = at
        raise
    except (
        CatalogError,
        cutover.CutoverError,
        activation.GatewayActivationError,
        gateway.GatewayError,
        release_peer.PeerError,
        release.ReleaseError,
        probe_runtime.GatewayProbeRuntimeError,
        runtime_docker.InferenceError,
        network_pool.NetworkPoolError,
    ) as error:
        code = error.args[0] if len(error.args) == 1 else None
        if type(code) is not str or code not in ERROR_CODES:
            code = "gateway_switch_failed"
        raise SwitchError(code, at=at) from None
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
        raise SwitchError("gateway_switch_failed", at=at) from None


def _require(condition, code):
    if not condition:
        raise SwitchError("gateway_switch_" + code)


def _same(left, right, code="standby_changed"):
    _require(private_io.canonical(left) == private_io.canonical(right), code)


def require_compatible_boundary(config, store, docker_runner, guard):
    """Check sealed settings and live public generation before the receipt."""
    with check(SwitchCheck.COMPATIBILITY):
        names = set(os.listdir(store.fd))
        if (
            bindings.JOURNAL in names
            or not {
                "active.json",
                bindings.ROUTED,
                bindings.STANDBY,
            }
            <= names
        ):
            return
        standby = bindings.standby_release(store)
        if standby is None:
            return
        routed = release_peer.read_pointer(store)
        routed_gateway, routed_prepared, _proof = release_peer._gateway(
            store, routed
        )
        standby_plans = release_peer._records(
            store.fd, bindings.STANDBY, {"compose.json", "prepared.json"}
        )
        target_gateway = standby_plans["compose.json"]
        routed_release = _sealed_release(
            store, routed, routed_gateway, routed_prepared, "routed_changed"
        )
        target_release = _sealed_release(
            store,
            standby,
            target_gateway,
            standby_plans["prepared.json"],
            "standby_changed",
        )
        _same(
            bindings.switch_profile(
                routed_gateway, routed_release["compose.json"]
            ),
            bindings.switch_profile(
                target_gateway, target_release["compose.json"]
            ),
            "incompatible_boundary",
        )
        _require(
            bindings.compatible_public_entry(
                config,
                _sealed_public_entry(routed_release),
                _sealed_public_entry(target_release),
            ),
            "incompatible_boundary",
        )
    _verify_shared_entry(config, target_release, docker_runner, guard)


def _sealed_release(store, identity, gateway, prepared, code):
    records = release_peer._release(store, identity)
    _require(
        all(
            prepared.get(key) == identity[key]
            for key in ("release_project", "revision")
        )
        and prepared["compose_sha256"] == execution.digest_record(gateway)
        and prepared["release_complete_sha256"]
        == execution.digest_record(records["complete.json"])
        and prepared["release_lease_sha256"]
        == execution.digest_record(records["lease.json"]),
        code,
    )
    return records


def _sealed_public_entry(release):
    return (
        release["compose.json"]["x-depositar-plan"].get("native_public"),
        release["complete.json"],
    )


def _verify_shared_entry(config, release, docker_runner, guard):
    profile, receipt = _sealed_public_entry(release)
    entry = config.native_public_entry
    subnet = None if entry is None else entry.edge_tls_subnet
    with check(SwitchCheck.ORIGIN):
        _same(
            subnet,
            bindings.edge_subnet(config, profile, receipt),
            "incompatible_boundary",
        )
    with ExitStack() as transport:
        docker = None
        if profile is not None:
            with check(SwitchCheck.PUBLIC_ENTRY):
                docker, _verify = activation._docker_client(
                    transport, docker_runner, time.monotonic() + 60, 12
                )
        with check(SwitchCheck.ORIGIN):
            _hold_origin(guard, config.state_root, subnet, docker)
        if profile is not None:
            with check(SwitchCheck.PUBLIC_ENTRY):
                _verify_public_generation(release, profile, docker)


def _hold_origin(guard, root, subnet, docker):
    def command(arguments):
        return docker.call(arguments).decode("utf-8")

    try:
        guard.enter_context(edge_tls.switch_origin(root, subnet, command))
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        _require(False, "incompatible_boundary")


def _verify_public_generation(release, profile, docker):
    target = release["complete.json"]["container_ids"]["web"]
    activation._require(
        type(target) is str
        and activation.preflight.IDENTIFIER.fullmatch(target),
        "public_contract_changed",
    )
    try:
        entry = activation.preflight.compatible_running_entry(
            docker.call, profile
        )
    except activation.preflight.PublicEntryPreflightError:
        activation._require(False, "public_contract_changed")
    activation.verify_public_generations(docker, profile, entry, target)


def switch_gateway(
    config,
    store,
    revision,
    catalog_plan,
    *,
    repo_root,
    source_runner=None,
    docker_runner=None,
    catalog_runner=None,
    gpu_runner=None,
    http_probe=None,
):
    """Route the sealed standby binding; never retry after the intent."""
    with check(SwitchCheck.STATE):
        _require(
            isinstance(config, ProductConfig)
            and isinstance(store, StateStore)
            and store.root == config.state_root
            and os.geteuid() != 0,
            "product_state_invalid",
        )
        deadline = time.monotonic() + activation.TOTAL_SECONDS
        _require(bindings.JOURNAL not in os.listdir(store.fd), "journal_open")
        _require(
            http_probe is None or callable(http_probe), "http_probe_invalid"
        )
        pointer = release_peer.read_pointer(store)
        _require(pointer is not None, "route_required")
        standby = bindings.standby_release(store)
        _require(standby is not None, "standby_required")
        target_revision = standby["revision"]
    with check(SwitchCheck.PREPARATION):
        prepared = _prepared_target(
            config,
            store,
            target_revision,
            catalog_plan,
            repo_root,
            source_runner,
            operator_revision=revision,
        )
    with (
        check(SwitchCheck.CATALOG),
        release_peer.routing_catalog(
            config,
            store,
            catalog_plan,
            lambda: standby,
            repo_root=Path(repo_root),
            runner=catalog_runner,
        ) as context,
    ):
        if target_revision != revision:
            context = {**context, "client_revision": target_revision}
        return _Switch(
            config,
            store,
            target_revision,
            context,
            Path(repo_root),
            prepared,
            pointer,
            deadline,
            source_runner,
            operator_revision=revision,
        ).run(
            docker_runner,
            gpu_runner,
            probe_runtime.verify_gateway_from_image
            if http_probe is None
            else http_probe,
        )


def _prepared_target(
    config,
    store,
    revision,
    plan,
    repo_root,
    source_runner,
    *,
    operator_revision,
):
    prepared = gateway.read_prepared_gateway(
        config,
        store,
        revision,
        plan,
        repo_root=repo_root,
        source_runner=source_runner,
        operator_revision=operator_revision,
    )
    _require(
        prepared.get("binding") == bindings.STANDBY
        and prepared.get("preparation_reused") is True,
        "standby_required",
    )
    return prepared


class _Layout:
    """The names each directory must hold at the current switch step."""

    def __init__(self, previous):
        self.target = gateway.FILES | (
            {bindings.PREVIOUS} if previous else set()
        )
        self.routed = gateway.FILES | {"activation"}
        self.routed_routes = gateway.ROUTES | {"active.conf"}
        self.journal = None
        # Where each binding directory is, relative to the state root.
        self.target_at, self.routed_at = bindings.STANDBY, bindings.ROUTED
        self.target_previous = previous
        self.routed_previous = None


class _Switch:
    def __init__(
        self,
        config,
        store,
        revision,
        context,
        repo,
        prepared,
        pointer,
        deadline,
        source_runner,
        *,
        operator_revision=None,
    ):
        self.config, self.store, self.revision = config, store, revision
        self.operator_revision = operator_revision or revision
        self.context, self.repo, self.prepared = context, repo, prepared
        self.pointer, self.deadline = pointer, deadline
        self.source_runner = source_runner
        self.root = config.state_root
        self.journal_fd = None
        self.journal_records = {}
        self.activation_fd = self.probe_fd = None
        self.activation_records, self.probe_records = {}, {}
        self.routes = {"active": None}
        # True only inside the outage; see state_check.
        self.in_outage = False

    # Sealed records ------------------------------------------------------

    def _binding_location(self, name):
        if name == SWAP_BINDING:
            return self.journal_fd, self.root / bindings.JOURNAL / name
        return self.store.fd, self.root / name

    def _read_target(self, state, at=bindings.STANDBY):
        """B's binding and release slot, bound to its preparation."""
        prepared = self.prepared
        parent, _path = self._binding_location(at)
        self.target_fd = private_io.open_child_directory(parent, at)
        state.callback(os.close, self.target_fd)
        self.target_routes_fd = private_io.open_child_directory(
            self.target_fd, "routes"
        )
        state.callback(os.close, self.target_routes_fd)
        names = set(os.listdir(self.target_fd))
        previous = None
        if bindings.PREVIOUS in names:
            previous = image_build._record(self.target_fd, bindings.PREVIOUS)
        self.preparation = {
            name: image_build._record(self.target_fd, name)
            for name in gateway.FILES - {"routes"}
        }
        _same(
            self.preparation["prepared.json"],
            {
                key: value
                for key, value in prepared.items()
                if key not in {"preparation_reused", "binding"}
            },
            "standby_changed",
        )
        _require(
            previous is None
            or previous.get("release_project") == prepared["release_project"]
            and previous.get("prepared_sha256")
            == execution.digest_record(self.preparation["prepared.json"]),
            "standby_changed",
        )
        self.candidate = private_io.read_file(
            self.target_routes_fd,
            "candidate.conf",
            mode=0o600,
            max_bytes=gateway.MAX_ROUTE_BYTES,
        )
        _same(
            hashlib.sha256(self.candidate).hexdigest(),
            prepared["route_sha256"],
            "standby_changed",
        )
        self.parents = private_io.open_child_directory(
            self.store.fd, "releases"
        )
        state.callback(os.close, self.parents)
        self.slot_name = prepared["release_project"].removeprefix(
            "depositar-ai-"
        )
        self.slot = private_io.open_child_directory(
            self.parents, self.slot_name
        )
        state.callback(os.close, self.slot)
        self.records = {
            filename: image_build._record(self.slot, filename)
            for filename in release.FILES
        }
        self.completed = self.records["complete.json"]
        self.lease = self.records["lease.json"]
        self.compose = self.records["compose.json"]
        _same(
            execution.digest_record(self.completed),
            prepared["release_complete_sha256"],
            "standby_changed",
        )
        _same(
            execution.digest_record(self.lease),
            prepared["release_lease_sha256"],
            "standby_changed",
        )
        return previous

    def _read_routed(self, state, at=bindings.ROUTED, project=None):
        """A's binding: what the peer loader verifies, kept for each check.

        A recovery passes the other release's place and project.
        """
        parent, _path = self._binding_location(at)
        self.routed_fd = private_io.open_child_directory(parent, at)
        state.callback(os.close, self.routed_fd)
        self.routed_routes_fd = private_io.open_child_directory(
            self.routed_fd, "routes"
        )
        state.callback(os.close, self.routed_routes_fd)
        self.routed_prepared = image_build._record(
            self.routed_fd, "prepared.json"
        )
        _require(
            self.routed_prepared.get("release_project")
            == (project or self.pointer["release_project"]),
            "routed_changed",
        )

    # Checks between steps ------------------------------------------------

    def state_check(self):
        store, layout = self.store, self.layout
        # Nothing in the outage reads the checkout, so its two Git commands
        # run before the outage and at the first check after it instead of
        # at each of its steps.
        if not self.in_outage:
            inference._source_revision(
                self.repo, self.operator_revision, self.source_runner
            )
        store._check_directory()
        _same(store.read("active.json"), self.pointer, "pointer_changed")
        private_io.verify_directory(self.parents, self.root / "releases")
        private_io.verify_directory(
            self.slot, self.root / "releases" / self.slot_name
        )
        _require(
            set(os.listdir(self.slot)) == release.FILES, "release_changed"
        )
        for filename, value in self.records.items():
            _same(
                image_build._record(self.slot, filename),
                value,
                "release_changed",
            )
        self._check_target(layout)
        self._check_routed(layout)
        if self.journal_fd is not None:
            private_io.verify_directory(
                self.journal_fd, self.root / bindings.JOURNAL
            )
            _require(
                set(os.listdir(self.journal_fd)) == layout.journal,
                "journal_changed",
            )
            for filename, value in self.journal_records.items():
                _same(
                    image_build._record(self.journal_fd, filename),
                    value,
                    "journal_changed",
                )
        _require(time.monotonic() < self.deadline, "deadline")

    def _check_target(self, layout):
        path = self._binding_location(layout.target_at)[1]
        private_io.verify_directory(self.target_fd, path)
        _require(
            set(os.listdir(self.target_fd)) == layout.target,
            "standby_changed",
        )
        for filename, value in self.preparation.items():
            _same(
                image_build._record(self.target_fd, filename),
                value,
                "standby_changed",
            )
        if layout.target_previous is not None:
            _same(
                image_build._record(self.target_fd, bindings.PREVIOUS),
                layout.target_previous,
                "standby_changed",
            )
        private_io.verify_directory(self.target_routes_fd, path / "routes")
        activation._verify_activation_epoch(
            path,
            self.activation_fd,
            self.activation_records,
            self.probe_fd,
            self.probe_records,
        )
        activation._verify_routes(
            self.target_routes_fd, self.candidate, self.routes["active"]
        )

    def _check_routed(self, layout):
        if layout.routed is None:
            return
        private_io.verify_directory(
            self.routed_fd, self._binding_location(layout.routed_at)[1]
        )
        _require(
            set(os.listdir(self.routed_fd)) == layout.routed,
            "routed_changed",
        )
        _same(
            image_build._record(self.routed_fd, "prepared.json"),
            self.routed_prepared,
            "routed_changed",
        )
        _require(
            set(os.listdir(self.routed_routes_fd)) == layout.routed_routes,
            "routed_changed",
        )
        if layout.routed_previous is not None:
            _same(
                image_build._record(self.routed_fd, bindings.PREVIOUS),
                layout.routed_previous,
                "routed_changed",
            )

    def publish(self, filename, value):
        self.state_check()
        private_io.write_json(
            self.activation_fd,
            filename,
            value,
            max_bytes=image_build.MAX_RECORD_BYTES,
        )
        self.activation_records[filename] = value

    def journal(self, filename, value):
        self.state_check()
        private_io.write_json(
            self.journal_fd,
            filename,
            value,
            max_bytes=image_build.MAX_RECORD_BYTES,
        )
        self.journal_records[filename] = value
        self.layout.journal.add(filename)

    # The switch ----------------------------------------------------------

    def run(self, docker_runner, gpu_runner, http_probe):
        with check(SwitchCheck.AUTHORITY):
            # Read a previous release's own build instead of the candidate.
            switching_back = bindings.standby_is_previous(self.store)
            auth = self._authorities(
                own_images=switching_back
                or self.operator_revision != self.revision
            )
        with ExitStack() as state:
            with check(SwitchCheck.BINDINGS):
                previous = self._read_target(state)
                _require(
                    (previous is not None) == switching_back,
                    "standby_changed",
                )
                self._read_routed(state)
                self.layout = _Layout(previous)
                self._check_retirement_capacity(previous)
            with check(SwitchCheck.GATEWAY_PLAN):
                plan = self._gateway_plan(auth)
            with cutover.track_switch(self.store), ExitStack() as transport:
                result = self._switch(
                    state,
                    transport,
                    auth,
                    plan,
                    docker_runner,
                    gpu_runner,
                    http_probe,
                )
            with check(SwitchCheck.FINISH):
                return self._finish(auth, *result)

    def _authorities(self, *, own_images):
        return activation._read_authorities(
            self.config,
            self.store,
            self.context,
            self.repo,
            self.revision,
            self.source_runner,
            own_images=own_images,
            operator_revision=self.operator_revision,
        )

    def _check_retirement_capacity(self, previous):
        moves = [
            (self.routed_fd, "activation"),
            (self.routed_routes_fd, "active.conf"),
        ]
        if previous is not None:
            moves.append((self.target_fd, bindings.PREVIOUS))
        try:
            # The journal writes intent, removal and exchange records.
            teardown.require_retirement_capacity(
                self.store, moves, pending=3 * image_build.MAX_RECORD_BYTES
            )
        except teardown.TeardownError:
            raise SwitchError("gateway_switch_retired_capacity") from None

    def _gateway_plan(self, auth):
        """The target's gateway image proof and compose files.

        :return: ``(proof, native, gateway_compose)``.
        """
        _same(
            auth.images["source_manifest_sha256"],
            self.prepared["source_manifest_sha256"],
            "standby_changed",
        )
        proof = auth.images["images"][gateway_runtime.ROLE]
        _same(proof, self.prepared["gateway_image_proof"], "standby_changed")
        gateway_compose = self.preparation["compose.json"]
        gateway_runtime._plan(gateway_compose, self.compose, self.lease, proof)
        native = {
            field: copy.deepcopy(gateway_compose[field])
            for field in ("name", "services", "networks")
        }
        _require(b"$" not in private_io.canonical(native), "standby_changed")
        return proof, native, gateway_compose

    def _open(self, transport, auth, docker_runner):
        return activation._open_runtime(
            transport,
            self.config,
            self.store,
            self.context,
            self.revision,
            auth,
            self.compose,
            docker_runner=docker_runner,
            deadline=self.deadline,
        )

    def _peer_identity(self):
        """The fields the peer loaders compare with this release."""
        return {
            "project": self.compose["name"],
            "bundle_id": self.context["bundle"].bundle_id,
            "manifest_sha256": self.context["plan"]["manifest_sha256"],
        }

    def _verified_host(
        self,
        runtime,
        auth,
        proof,
        gpu_runner,
        host_for,
        *,
        native_gateway=None,
        private=True,
    ):
        """Prove everything once through one view of the host.

        ``host_for(built)`` returns that view. A private view sees this
        release without a gateway, so its proof must be the one the release
        completion recorded.

        :return: ``(built, host)``, the gateway image and the host view.
        """
        with check(SwitchCheck.GATEWAY_IMAGE):
            built = activation._gateway_image(
                runtime.docker, auth.source_plan, proof, self.revision
            )
        with check(SwitchCheck.PUBLIC_ENTRY):
            entry = None
            if native_gateway is not None:
                entry = activation.verify_public_target(
                    runtime, self.compose, native_gateway, built
                )
        host = host_for(built)
        host.lease = self.lease
        _same(
            catalog_records.verify_authority(
                self.context,
                observe_runtime=host.observe,
                deadline=self.deadline,
            ),
            auth.catalog,
            "authority_changed",
        )
        host.verify_peer_authority(deadline=self.deadline)
        with check(SwitchCheck.PUBLIC_ENTRY):
            if native_gateway is not None:
                activation.verify_public_generations(
                    runtime.docker,
                    self.compose["x-depositar-plan"].get("native_public"),
                    entry,
                    host.last[1]["container_ids"]["web"],
                )
        if private:
            _same(
                {field: self.completed[field] for field in host.last[1]},
                host.last[1],
                "release_changed",
            )
        with check(SwitchCheck.GPU):
            host.verify_gpu_ownership(self.config, gpu_runner)
        return built, host

    def _checker(self, runtime, auth, built):
        def check():
            activation._check_authorities(
                self.config,
                self.store,
                self.context,
                self.revision,
                auth,
                runtime,
                built,
            )

        return check

    def _require_budget(self, docker):
        _require(
            docker.max_commands - docker.calls >= REMAINING_COMMANDS,
            "command_budget",
        )

    def _identity(self, auth, native, private_proof):
        """A fresh activation identity with its own probe run."""
        return {
            **activation._identity(
                self.revision,
                self.compose,
                self.context,
                auth,
                self.preparation,
                native,
                self.candidate,
            ),
            "private_release_proof_sha256": execution.digest_record(
                private_proof
            ),
            "probe_run_id": uuid.uuid4().hex,
            "active_changed": False,
            "confers_runtime_authority": False,
        }

    def _switch(
        self,
        state,
        transport,
        auth,
        plan,
        docker_runner,
        gpu_runner,
        http_probe,
    ):
        proof, native, gateway_compose = plan
        runtime, routed_peer, built, private_proof, verify_authority = (
            self._preflight(
                state,
                transport,
                auth,
                proof,
                native,
                docker_runner,
                gpu_runner,
            )
        )
        docker = runtime.docker
        with check(SwitchCheck.INTENT):
            identity = self._identity(auth, native, private_proof)
            self._write_intent(state, identity)
        with self._outage():
            with (
                check(SwitchCheck.STOP),
                phase_timer.phase("gateway_outage_stop"),
            ):
                self._remove_gateway(docker, routed_peer)
            with (
                check(SwitchCheck.EXCHANGE),
                phase_timer.phase("gateway_outage_exchange"),
            ):
                self._exchange()
            routed = self._start(
                state,
                runtime,
                (identity, native, gateway_compose),
                (built, proof, private_proof),
                routed_peer.unrouted(),
                routed_peer.ingress_id,
                private_network_id=routed_peer.private_network_id,
            )
        with self._accepting_route(docker_runner):
            routed_proof = self._routed(identity)
            acceptance = self._acceptance(
                state,
                runtime,
                auth,
                identity,
                routed,
                verify_authority,
                gpu_runner,
                http_probe,
            )
            transport.close()
        return identity, routed_proof, acceptance, routed_peer.project

    def _preflight(
        self, state, transport, auth, proof, native, docker_runner, gpu_runner
    ):
        with cutover.preflight(
            self.store, self.revision, kind="switch"
        ) as checks:
            with checks.checking("site_lock"), check(SwitchCheck.STATE):
                self.store._check_directory()
            with checks.checking(
                "configuration", "images", "gpu_ownership", "networks"
            ):
                values = self._observe_cutover(
                    state,
                    transport,
                    auth,
                    proof,
                    native,
                    docker_runner,
                    gpu_runner,
                )
            with checks.checking("disk"), check(SwitchCheck.DISK):
                try:
                    cutover.disk_capacity(self.config, values[0].docker)
                except cutover.CHECK_ERRORS:
                    raise SwitchError(
                        "gateway_switch_disk_capacity_unverified"
                    ) from None
            with checks.checking("configuration"), check(SwitchCheck.BUDGET):
                self._require_budget(values[0].docker)
            checks.report.update(previous_revision=self.pointer["revision"])
        return values

    def _observe_cutover(
        self, state, transport, auth, proof, native, docker_runner, gpu_runner
    ):
        with check(SwitchCheck.RUNTIME):
            runtime = self._open(transport, auth, docker_runner)
        docker = runtime.docker
        with check(SwitchCheck.PEER):
            routed_peer = self._load_routed_peer(state, runtime, auth, native)
        with check(SwitchCheck.HOST):
            built, host = self._verified_host(
                runtime,
                auth,
                proof,
                gpu_runner,
                lambda _built: release._Host(
                    *runtime.host_args, peer=routed_peer
                ),
                native_gateway=native,
            )
        verify_authority = self._checker(runtime, auth, built)
        with check(SwitchCheck.RECHECK):
            verify_authority()
        private_proof = host.last[1]
        with check(SwitchCheck.COMPOSE):
            self._validate_compose(docker, native)
        with check(SwitchCheck.NETWORK):
            network_pool.preflight_retained(
                docker.call,
                (
                    routed_peer.ingress_id,
                    *(
                        (routed_peer.private_network_id,)
                        if routed_peer.private_network_id is not None
                        else ()
                    ),
                ),
            )
        with check(SwitchCheck.BINDINGS):
            self.state_check()
        return runtime, routed_peer, built, private_proof, verify_authority

    def _load_routed_peer(self, state, runtime, auth, native):
        routed_peer = release_peer.load(
            self.config,
            self.store,
            runtime.docker,
            self.pointer,
            identity=self._peer_identity(),
            source_plan=auth.source_plan,
            render=runtime.render,
            catalogs=release_peer.catalogs(
                self.config, state, runtime.docker, self.context
            ),
        )
        _require(routed_peer is not None, "route_required")
        activation._require(
            routed_peer.gateway_networks
            == composition.owned_gateway_networks(native),
            "public_contract_changed",
        )
        return routed_peer

    def _write_intent(self, state, identity):
        self.journal_fd = private_io.open_child_directory(
            self.store.fd, bindings.JOURNAL, create=True
        )
        state.callback(os.close, self.journal_fd)
        self.layout.journal = set()
        self.journal(
            "intent.json",
            {
                "schema_version": 1,
                "status": "switch_started",
                "pointer_sha256": execution.digest_record(self.pointer),
                "from_release_project": self.pointer["release_project"],
                "from_revision": self.pointer["revision"],
                "to_release_project": self.compose["name"],
                "to_revision": self.revision,
                "to_prepared_sha256": identity["prepared_sha256"],
                "drain_seconds": DRAIN_SECONDS,
            },
        )

    @contextmanager
    def _outage(self):
        """Time the outage; its state checks skip the checkout."""
        with phase_timer.phase("gateway_outage"):
            self.in_outage = True
            try:
                yield
            finally:
                self.in_outage = False

    def _validate_compose(self, docker, native):
        """Let Compose validate the gateway file before the outage.

        ``_start`` publishes the same canonical bytes as ``compose.json``,
        and each state check holds them unchanged until ``compose up``
        reads that file. The file names only absolute paths, so the state
        root, which always exists, serves as its project directory here.
        """
        cutover._compose_check(docker, self.root, native)

    def _serve(self, docker, gateway_id, proof, identity, *, status):
        """Record the running gateway with its proof, then load the route.

        The caller records the reload with ``_routed``.
        """
        self.publish(
            "created.json",
            {**identity, "status": status, "proof": proof},
        )
        self.state_check()
        activation._route(
            docker,
            gateway_id,
            self.target_routes_fd,
            self.candidate,
            self.state_check,
            self.routes,
        )

    def _routed(self, identity):
        """Record the reload; return the proof recorded with the gateway."""
        created = self.activation_records["created.json"]
        self.publish(
            "routed.json",
            {
                **identity,
                "status": "route_reloaded",
                "created_sha256": execution.digest_record(created),
            },
        )
        return created["proof"]

    @contextmanager
    def _accepting_route(self, docker_runner):
        """Withdraw a rejected route and retain its recovery journal."""
        with check(SwitchCheck.ACCEPTANCE):
            try:
                yield
            except Exception:
                proof = self.activation_records["created.json"]["proof"]
                gateway_id = proof["container_ids"][gateway_runtime.ROLE]
                # The acceptance client may already have exhausted its budget.
                with check(SwitchCheck.STOP), ExitStack() as transport:
                    docker, _verify = activation._docker_client(
                        transport, docker_runner, time.monotonic() + 15, 1
                    )
                    teardown.drain_gateway(docker, gateway_id)
                raise

    def _acceptance(
        self, state, runtime, auth, identity, routed, check, gpu_runner, probe
    ):
        """Search through the new route, then prove the runtime again."""
        routed_proof = self.activation_records["created.json"]["proof"]
        self.probe_fd = private_io.open_child_directory(
            self.activation_fd, "probe", create=True
        )
        state.callback(os.close, self.probe_fd)
        self.state_check()
        acceptance, self.probe_records = activation._accept(
            probe,
            runtime,
            auth,
            identity,
            self.probe_fd,
            self.root / bindings.ROUTED / "activation/probe",
        )
        activation.verify_public_route(
            runtime.docker,
            self.compose["x-depositar-plan"].get("native_public"),
            routed_proof["container_ids"][gateway_runtime.ROLE],
        )
        self.state_check()
        # The catalog cannot change with a route; one cheap snapshot proves
        # the new gateway and both releases again.
        routed.observe()
        _same(
            routed.last[1], routed_proof, "runtime_changed_during_acceptance"
        )
        routed.verify_gpu_ownership(self.config, gpu_runner)
        check()
        runtime.verify_client()
        return acceptance

    def _remove_gateway(self, docker, routed_peer):
        """Drain and remove A's gateway; its ingress network stays."""
        _drain(docker, routed_peer.gateway_id, routed_peer.gateway_networks)
        self.journal(
            "stopped.json",
            {
                "schema_version": 1,
                "status": "gateway_removed",
                "container_id": routed_peer.gateway_id,
                "ingress_network_id": routed_peer.ingress_id,
            },
        )

    def _move(self, source_fd, name, target_fd, target_name):
        os.rename(
            name, target_name, src_dir_fd=source_fd, dst_dir_fd=target_fd
        )
        os.fsync(source_fd)
        os.fsync(target_fd)

    def _arrange_bindings(self):
        """Complete the three renames, including a partial prior exchange."""
        layout = self.layout
        if (layout.target_at, layout.routed_at) == (
            bindings.ROUTED,
            bindings.STANDBY,
        ):
            return
        if SWAP_BINDING not in layout.journal:
            self._move_binding("routed_at", SWAP_BINDING)
        if layout.target_at == SWAP_BINDING:
            self._move_binding("routed_at", bindings.STANDBY)
            self._move_binding("target_at", bindings.ROUTED)
        else:
            self._move_binding("target_at", bindings.ROUTED)
            self._move_binding("routed_at", bindings.STANDBY)

    def _move_binding(self, field, to):
        layout = self.layout
        at = getattr(layout, field)
        if at == to:
            return
        source_fd, _path = self._binding_location(at)
        target_fd, _path = self._binding_location(to)
        self._move(source_fd, at, target_fd, to)
        if at == SWAP_BINDING:
            layout.journal.remove(SWAP_BINDING)
        if to == SWAP_BINDING:
            layout.journal.add(SWAP_BINDING)
        setattr(layout, field, to)

    def _exchange(self):
        """Give B's binding the routed name and keep A's as previous."""
        layout = self.layout
        self.state_check()
        self._move(self.routed_fd, "activation", self.journal_fd, "activation")
        layout.routed -= {"activation"}
        layout.journal.add("activation")
        self._move(
            self.routed_routes_fd,
            "active.conf",
            self.journal_fd,
            "active.conf",
        )
        layout.routed_routes = set(gateway.ROUTES)
        layout.journal.add("active.conf")
        if layout.target_previous is not None:
            self._move(
                self.target_fd,
                bindings.PREVIOUS,
                self.journal_fd,
                bindings.PREVIOUS,
            )
            layout.target -= {bindings.PREVIOUS}
            layout.target_previous = None
            layout.journal.add(bindings.PREVIOUS)
        self.state_check()
        self._arrange_bindings()
        previous = self._previous_record(self.routed_prepared)
        self.state_check()
        private_io.write_json(
            self.routed_fd,
            bindings.PREVIOUS,
            previous,
            max_bytes=image_build.MAX_RECORD_BYTES,
        )
        layout.routed |= {bindings.PREVIOUS}
        layout.routed_previous = previous
        self.journal(
            "exchanged.json",
            {"schema_version": 1, "status": "bindings_exchanged"},
        )

    def _previous_record(self, prepared):
        """The record that marks the routed release's binding as previous."""
        return {
            "schema_version": 1,
            "status": "previous_binding",
            "release_project": self.pointer["release_project"],
            "revision": self.pointer["revision"],
            "prepared_sha256": execution.digest_record(prepared),
            "activation_complete_sha256": self.pointer[
                "activation_complete_sha256"
            ],
        }

    def _begin_epoch(self, state, identity, native):
        """Open the routed binding's activation records for one attempt."""
        self.activation_fd = private_io.open_child_directory(
            self.target_fd, "activation", create=True
        )
        state.callback(os.close, self.activation_fd)
        self.layout.target |= {"activation"}
        self.publish("intent.json", identity)
        self.publish("compose.json", native)
        self.state_check()

    def _start(
        self,
        state,
        runtime,
        records,
        images,
        peer,
        ingress_id,
        *,
        private_network_id=None,
    ):
        """Start, prove and route the target's gateway inside the outage.

        :param records: ``(identity, native, gateway_compose)``.
        :param images: ``(built, proof, private_proof)``.
        :param peer: the other release, which runs without a gateway.
        :param ingress_id: the kept ingress network.
        :return: ``routed``, the gateway's host view; ``routed.last[1]``
            is the proof ``created.json`` records.
        """
        identity, native, gateway_compose = records
        built, proof, private_proof = images
        docker = runtime.docker
        with (
            check(SwitchCheck.START),
            phase_timer.phase("gateway_outage_start"),
        ):
            self._begin_epoch(state, identity, native)
            bootstrap = activation.bootstrap_route(
                "private" in native["networks"]
            )
            private_io.write_file(
                self.target_routes_fd,
                "active.conf",
                bootstrap,
                max_bytes=gateway.MAX_ROUTE_BYTES,
            )
            self.routes["active"] = bootstrap
            self.state_check()
            # _validate_compose checked these bytes before the outage.
            ids, network = activation._start_gateway(
                docker,
                self.root / bindings.ROUTED,
                self.state_check,
                ingress_id=ingress_id,
                private_network_id=private_network_id,
                gateway=native,
                validated=True,
                wait=False,
            )
        with (
            check(SwitchCheck.READY),
            phase_timer.phase("gateway_outage_ready"),
        ):
            _ready(docker, ids[0])
        with (
            check(SwitchCheck.PROOF),
            phase_timer.phase("gateway_outage_proof"),
        ):
            routed = activation._RoutedHost(
                *runtime.host_args,
                gateway_compose=gateway_compose,
                gateway_image=built,
                gateway_proof=proof,
                gateway_id=ids[0],
                ingress_id=network[0]["Id"],
                private_network_id=network[1]["Id"]
                if len(network) > 1
                else None,
                release_proof=private_proof,
                peer=peer,
                gateway_starting=True,
            )
            routed.lease = self.lease
            routed.observe()
            # Every later snapshot needs Docker's own healthy state.
            routed.gateway_starting = False
        with (
            check(SwitchCheck.ROUTE),
            phase_timer.phase("gateway_outage_route"),
        ):
            self._serve(
                docker,
                ids[0],
                routed.last[1],
                identity,
                status="bootstrap_running",
            )
        return routed

    def _finish(
        self, auth, identity, routed_proof, acceptance, previous, record=None
    ):
        """Publish the completion and pointer, then retire the journal.

        :param previous: the project of the release that stays as standby.
        :param record: extra fields for the retired journal's record.
        """
        config, store = self.config, self.store
        _same(
            catalog_records.read_authority(self.context),
            auth.catalog,
            "authority_changed",
        )
        _same(
            credentials.read_api_key_authority(config, store),
            auth.key,
            "authority_changed",
        )
        self.state_check()
        result = activation._completion(identity, routed_proof, acceptance)
        self.publish("complete.json", result)
        _require(
            set(self.activation_records) | {"probe"}
            == activation.ACTIVATION_FILES,
            "journal_changed",
        )
        self.state_check()
        with check(SwitchCheck.POINTER):
            pointer = activation._pointer(identity, result)
            store.write("active.json", pointer, replace=True)
        with check(SwitchCheck.RETIRE):
            retired = teardown._retire(
                store,
                "switch",
                [(store.fd, bindings.JOURNAL)],
                {
                    "from_release_project": previous,
                    "to_release_project": identity["release_project"],
                    **(record or {}),
                },
            )
        return {
            **result,
            "active_changed": True,
            "activation_performed": True,
            "previous_release_project": previous,
            "journal_retired": retired,
            **(record or {}),
        }


def _ready(docker, gateway_id):
    """Run the gateway's own health command in it until it passes.

    Docker first runs the same command one ``start_interval`` after the
    start; running it here instead lets the switch go on as soon as Nginx
    answers. The pauses add up to the health check's start period.
    """
    command = composition.gateway_health()["test"][1:]
    for delay in READY_DELAYS:
        time.sleep(delay)
        try:
            # The health check's own timeout.
            docker.call(["exec", gateway_id, *command], timeout=5)
        except runtime_docker.InferenceError as error:
            if str(error) != "inference_command_failed":
                raise
            continue
        return
    raise SwitchError("gateway_switch_gateway_unready")


def _drain(docker, gateway_id, networks):
    """Drain and remove the gateway while keeping its ingress network."""
    teardown.drain_gateway(docker, gateway_id)
    docker.call(["rm", gateway_id])
    _require(
        runtime_docker.project_inventory(docker, composition.GATEWAY_PROJECT)
        == ([], networks),
        "gateway_not_removed",
    )
