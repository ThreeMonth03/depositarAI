"""Bring the recorded runtime back after a container or host restart.

``recover-runtime`` runs from the checkout of the routed release. It reads
what the deployment recorded: the catalog authority, the inference slot,
the routed release with its gateway activation and, when one runs beside
it, the standby release with its binding. Before the operation receipt it
refuses an open switch journal, another operation's started receipt and
any record that is missing or does not match, and requires the host to
hold exactly the recorded containers and networks (``host.inspect``).

It then starts only recorded containers that are stopped, layer by layer
(catalog, inference, releases, gateway), waits for their health, and
proves the whole runtime again with the checks the original commands use:
images, model files and the inference record; the catalog authority, the
client leases and both releases in one host snapshot; the routed gateway
against its activation proof; the release acceptance probe with explicit
model warmup and a two-turn search; readiness of the standby release; and a
search through the gateway. A process that restarted in a recorded
container is the only difference accepted: ``host.successors`` maps its new
start to the start its record sealed, and every check runs with that map.

A passing run writes a new runtime epoch (``epoch``); the original records
stay as they are. The run never routes, recreates, removes or restarts a
running container, and never starts a model stack of its own.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
import time
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace

from search.operations.catalog import execution, query
from search.operations.config import ProductConfig
from search.operations.deployment import (
    composition,
    credentials,
    process_identity,
    runtime_docker,
    session_store,
)
from search.operations.deployment.gateway import (
    activation,
    bindings,
    probe_runtime,
    switch,
)
from search.operations.deployment.gateway import preparation as gateway
from search.operations.deployment.gateway import runtime as gateway_runtime
from search.operations.deployment.images import build as image_build
from search.operations.deployment.release import controller as release
from search.operations.deployment.release import peer as release_peer
from search.operations.deployment.release import probe as release_probe
from search.operations.deployment.restart import epoch, host
from search.operations.shared import private_io
from search.operations.state import (
    StateStore,
    operation_receipts,
    started_receipts,
)
from search.operations.state import close_interrupted as close_receipt

TOTAL_SECONDS = activation.TOTAL_SECONDS + host.START_SECONDS
PREFLIGHT_SECONDS = 120
INFERENCE_FILES = frozenset({"started.json", "compose.json", "complete.json"})

# Codes this module raises; a test keeps them in step with its literals.
OWN_CODES = frozenset(
    "runtime_recovery_" + code
    for code in (
        "candidate_changed",
        "deadline",
        "failed",
        "http_probe_invalid",
        "operation_started",
        "product_state_invalid",
        "record_missing",
        "records_changed",
        "records_invalid",
        "revision",
        "route_required",
        "runtime_changed",
        "standby_catalog_differs",
        "standby_not_ready",
        "switch_open",
    )
)
# Checks reused from other commands keep their own codes.
PASSED_CODES = frozenset(
    {
        "release_acceptance_blocked",
        "release_acceptance_invalid",
        "release_acceptance_probe_failed",
        "release_catalog_runtime_changed",
        "release_inference_receipt_changed",
        "release_session_store_unverified",
        "inference_command_budget",
        "inference_command_failed",
        "inference_command_timeout",
        "inference_gpu_ownership_blocked",
    }
)
ERROR_CODES = (
    OWN_CODES
    | host.ERROR_CODES
    | epoch.ERROR_CODES
    | switch.ERROR_CODES
    | PASSED_CODES
)
_REUSED_ERRORS = (
    host.HostError,
    epoch.EpochError,
    switch.SwitchError,
    activation.GatewayActivationError,
    gateway.GatewayError,
    release_peer.PeerError,
    release.ReleaseError,
    probe_runtime.GatewayProbeRuntimeError,
    runtime_docker.InferenceError,
    session_store.SessionStoreError,
)
_LOCAL_ERRORS = (
    OSError,
    ValueError,
    TypeError,
    KeyError,
    AttributeError,
    RecursionError,
    OverflowError,
)


class RestartError(ValueError):
    """Closed recovery failures; a refusal before the intent changed
    nothing.
    """


def _require(condition, code):
    if not condition:
        raise RestartError("runtime_recovery_" + code)


def _same(left, right, code="records_changed"):
    _require(private_io.canonical(left) == private_io.canonical(right), code)


@contextmanager
def _closed():
    """Report closed codes only; anything else is
    ``runtime_recovery_failed``.
    """
    try:
        yield
    except RestartError:
        raise
    except _REUSED_ERRORS as error:
        code = error.args[0] if len(error.args) == 1 else None
        if type(code) is str and code in ERROR_CODES:
            raise RestartError(code) from None
        raise RestartError("runtime_recovery_failed") from None
    except (*_LOCAL_ERRORS, subprocess.SubprocessError):
        raise RestartError("runtime_recovery_failed") from None


@contextmanager
def _records():
    """A record that is absent or does not match the others refuses."""
    try:
        yield
    except (RestartError, epoch.EpochError):
        raise
    except FileNotFoundError:
        raise RestartError("runtime_recovery_record_missing") from None
    except _LOCAL_ERRORS:
        raise RestartError("runtime_recovery_records_invalid") from None


def close_interrupted(store, revision):
    """Close this command's receipt that a killed run left started.

    The caller holds the product lock, which that run held until it ended.
    A recovery never writes the active pointer, so its receipt closes as
    failed when it is the one started receipt and came from this checkout.
    Any other started receipt refuses.

    :return: the closed receipt's name, or None when none is started.
    """
    with _closed():
        started = started_receipts(store)
        if not started:
            return None
        (name, value), *others = started.items()
        _require(
            not others
            and value["operation"] == "recover-runtime"
            and value["source_revision"] == revision,
            "operation_started",
        )
        close_receipt(store, name, value)
        return name


def _client(stack, runner, deadline, max_commands):
    """A bounded Docker client in a private, empty configuration directory."""
    client = Path(
        stack.enter_context(
            tempfile.TemporaryDirectory(prefix="depositar-runtime-recovery-")
        )
    )
    descriptor = private_io.open_directory(client)
    stack.callback(os.close, descriptor)

    def verify():
        private_io.verify_directory(descriptor, client)
        _require(not os.listdir(descriptor), "failed")

    return runtime_docker.Docker(
        client,
        runner,
        deadline=deadline,
        max_commands=max_commands,
        verify_client=verify,
    )


@contextmanager
def session(
    config,
    store,
    revision,
    catalog_plan,
    *,
    interrupted,
    repo_root,
    source_runner=None,
    docker_runner=None,
    catalog_runner=None,
):
    """Read and check everything before the operation receipt.

    Every refusal here leaves the state and the runtime as they were. The
    recovery holds the catalog operation lock until the caller leaves.

    :param interrupted: the receipt ``close_interrupted`` closed, if any.
    """
    with ExitStack() as stack:
        with _closed():
            _require(
                isinstance(config, ProductConfig)
                and isinstance(store, StateStore)
                and store.root == config.state_root
                and os.geteuid() != 0,
                "product_state_invalid",
            )
            pointer, prepared = _routed(store, revision)
            context = execution.load_context(
                config,
                catalog_plan,
                repo_root=Path(repo_root),
                runner=catalog_runner,
            )
            _require(
                context["bundle"].bundle_id == pointer["bundle_id"]
                and context["plan"]["manifest_sha256"]
                == pointer["manifest_sha256"],
                "candidate_changed",
            )
            stack.enter_context(execution.operation_lock(context))
            recovery = _Recovery(
                config,
                store,
                revision,
                context,
                Path(repo_root),
                prepared,
                pointer,
                time.monotonic() + TOTAL_SECONDS,
                source_runner,
            )
            recovery.interrupted = interrupted
            recovery.prepare(stack, docker_runner)
        yield recovery


def _routed(store, revision):
    """The active pointer and the routed binding's preparation."""
    names = set(os.listdir(store.fd))
    _require(bindings.JOURNAL not in names, "switch_open")
    _require(not started_receipts(store), "operation_started")
    _require("active.json" in names, "route_required")
    with _records():
        pointer = release_peer.read_pointer(store)
        descriptor = private_io.open_child_directory(store.fd, bindings.ROUTED)
        try:
            prepared = image_build._record(descriptor, "prepared.json")
        finally:
            os.close(descriptor)
        _require(
            prepared.get("release_project") == pointer["release_project"]
            and prepared.get("status") == "gateway_prepared",
            "records_invalid",
        )
    _require(pointer["revision"] == revision, "revision")
    return pointer, prepared


@contextmanager
def unrouted_sessions(store, docker_runner, sleep, *, project):
    """Verify Redis during the outage window before a recovery receipt."""
    with _closed(), ExitStack() as transport:
        names = set(os.listdir(store.fd))
        _require(bindings.JOURNAL not in names, "switch_open")
        _require(not started_receipts(store), "operation_started")
        _require(
            not names & {"active.json", bindings.ROUTED, bindings.STANDBY}
            and session_store.DIRECTORY in names,
            "route_required",
        )
        docker = _client(
            transport, docker_runner, time.monotonic() + PREFLIGHT_SECONDS, 128
        )
        with session_store.maintenance_recovery(
            store,
            docker,
            time.sleep if sleep is None else sleep,
            project=project,
        ) as recover:
            yield recover


class _Recovery(switch._Switch):
    """The switch's record readers and checks, for the routed release.

    The base class's ``target_*`` descriptors hold the routed release R in
    ``gateway/``; its ``routed_*`` descriptors hold the standby release S
    in ``gateway-standby/`` when one runs beside R.
    """

    interrupted = None

    # Records -------------------------------------------------------------

    def prepare(self, state, docker_runner):
        """Read every record and the host; change nothing."""
        self.fixed, self.standby = [], None
        self.epoch_fd = self.epoch_probe_fd = None
        self.epoch_records, self.epoch_probe_records = {}, {}
        with _records():
            self._read_target(state, at=bindings.ROUTED)
            self._read_activation(state)
            self._read_standby(state)
            self._read_inference(state)
            self.layout = self._layout()
            self.superseded = self._superseded()
            epoch.latest(self.store)
            epoch.require_room(self.store)
        self.auth = self._authorities(own_images=True)
        with _records():
            self.plan = self._gateway_plan(self.auth)
            _same(
                self.activation_records["compose.json"],
                self.plan[1],
                "records_invalid",
            )
            self.session_identity = (
                session_store.recorded(self.compose)
                if session_store.enabled(self.compose)
                else None
            )
            self.layers, self.networks = self._layers()
        self.state_check()
        with ExitStack() as transport:
            docker = _client(
                transport,
                docker_runner,
                time.monotonic() + PREFLIGHT_SECONDS,
                16,
            )
            self._inspect(docker)

    def _read_activation(self, state):
        """R's activation, bound to the pointer, the binding and R."""
        self.activation_fd = private_io.open_child_directory(
            self.target_fd, "activation"
        )
        state.callback(os.close, self.activation_fd)
        names = set(os.listdir(self.activation_fd))
        _require(names == activation.ACTIVATION_FILES, "records_invalid")
        self.activation_records = {
            name: image_build._record(self.activation_fd, name)
            for name in names - {"probe"}
        }
        self.probe_fd = private_io.open_child_directory(
            self.activation_fd, "probe"
        )
        state.callback(os.close, self.probe_fd)
        _require(
            set(os.listdir(self.probe_fd)) == activation.PROBE_FILES,
            "records_invalid",
        )
        self.probe_records = {
            name: private_io.read_file(
                self.probe_fd, name, mode=0o600, max_bytes=16384
            )
            for name in activation.PROBE_FILES
        }
        route = private_io.read_file(
            self.target_routes_fd,
            "active.conf",
            mode=0o600,
            max_bytes=gateway.MAX_ROUTE_BYTES,
        )
        complete = self.activation_records["complete.json"]
        _require(
            execution.digest_record(complete)
            == self.pointer["activation_complete_sha256"]
            and complete["status"] == "gateway_active"
            and complete["release_project"] == self.compose["name"]
            and complete["revision"] == self.revision
            and complete["prepared_sha256"]
            == execution.digest_record(self.preparation["prepared.json"])
            and complete["private_release_proof_sha256"]
            == execution.digest_record(self._release_proof())
            and complete["route_sha256"] == hashlib.sha256(route).hexdigest(),
            "records_invalid",
        )
        self.routes["active"] = route
        self.proof = complete["proof"]

    def _read_standby(self, state):
        """S's binding and release records, when S runs beside R."""
        self.standby = bindings.standby_release(self.store)
        if self.standby is None:
            return
        project = self.standby["release_project"]
        self._read_routed(state, at=bindings.STANDBY, project=project)
        names = set(os.listdir(self.routed_fd))
        _require(
            names in (gateway.FILES, gateway.FILES | {bindings.PREVIOUS}),
            "records_invalid",
        )
        self.standby_previous = (
            image_build._record(self.routed_fd, bindings.PREVIOUS)
            if bindings.PREVIOUS in names
            else None
        )
        self.standby_binding = (
            image_build._record(self.routed_fd, "compose.json"),
            self.routed_prepared,
        )
        release_peer._release(self.store, self.standby)
        self.standby_records = self._fix(
            state,
            self.parents,
            self.root / "releases" / project.removeprefix("depositar-ai-"),
            release.FILES,
        )
        # Recovery starts and proves one catalog; a standby release on
        # another catalog must first end its rollback window.
        _require(
            self.standby_records["lease.json"].get("catalog_project")
            == self.context["plan"]["project"],
            "standby_catalog_differs",
        )

    def _read_inference(self, state):
        complete = self.store.read("inference-candidate.json")
        name = complete["project"].removeprefix("depositar-ai-")
        parent = private_io.open_child_directory(self.store.fd, "inference")
        state.callback(os.close, parent)
        self.inference = self._fix(
            state, parent, self.root / "inference" / name, INFERENCE_FILES
        )
        _same(self.inference["complete.json"], complete, "records_invalid")

    def _fix(self, state, parent, path, files):
        """Read one slot's records; each check requires them unchanged."""
        descriptor = private_io.open_child_directory(parent, path.name)
        state.callback(os.close, descriptor)
        _require(set(os.listdir(descriptor)) == files, "records_invalid")
        records = {
            name: image_build._record(descriptor, name) for name in files
        }
        self.fixed.append((descriptor, path, records))
        return records

    def _layout(self):
        layout = switch._Layout(None)
        layout.target = gateway.FILES | {"activation"}
        layout.target_at, layout.routed_at = bindings.ROUTED, bindings.STANDBY
        layout.routed = None
        if self.standby is not None:
            layout.routed = set(os.listdir(self.routed_fd))
            layout.routed_routes = set(gateway.ROUTES)
            layout.routed_previous = self.standby_previous
        return layout

    def _superseded(self):
        """Failed recover-runtime receipts a completed run supersedes."""
        names = sorted(
            name
            for name in os.listdir(self.store.fd)
            if name.startswith("op-")
        )
        return [
            name
            for name, value in zip(names, operation_receipts(self.store))
            if value["operation"] == "recover-runtime"
            and value["status"] == "failed"
        ]

    def _release_proof(self):
        return {key: self.completed[key] for key in release_peer.RELEASE_PROOF}

    def _release_layer(self, name, complete):
        return host.Layer(
            name,
            complete["project"],
            dict(complete["container_ids"]),
            dict(complete["image_ids"]),
        )

    def _inference_networks(self):
        """Inference records key networks by Compose key; name them."""
        names = self.inference["compose.json"].get("networks")
        _require(type(names) is dict, "records_invalid")
        result = {}
        for key, value in self.inference["complete.json"][
            "network_ids"
        ].items():
            entry = names.get(key)
            _require(
                type(entry) is dict and type(entry.get("name")) is str,
                "records_invalid",
            )
            result[entry["name"]] = value
        return result

    def _layers(self):
        """The recorded layers in start order and every recorded network."""
        runtime = self.auth.catalog["runtime"]
        catalog = self.context["plan"]["project"]
        inference_complete = self.inference["complete.json"]
        layers = [
            host.Layer(
                "catalog",
                catalog,
                dict(runtime["container_ids"]),
                {
                    role: item["image_id"]
                    for role, item in execution.load_images(
                        self.context
                    ).items()
                },
            ),
            self._release_layer("inference", inference_complete),
            self._release_layer("release", self.completed),
        ]
        recorded = [
            self._inference_networks(),
            self.completed["network_ids"],
            self.proof["network_ids"],
        ]
        if self.standby is not None:
            standby = self.standby_records["complete.json"]
            layers.append(self._release_layer("standby", standby))
            recorded.append(standby["network_ids"])
        role = gateway_runtime.ROLE
        layers.append(
            host.Layer(
                "gateway",
                composition.GATEWAY_PROJECT,
                {role: self.proof["container_ids"][role]},
                {role: self.prepared["gateway_image_proof"]["image_id"]},
            )
        )
        networks = {catalog + "_search_backend": runtime["network_id"]}
        for network_ids in recorded:
            for name, value in network_ids.items():
                _require(
                    networks.setdefault(name, value) == value,
                    "records_invalid",
                )
        if self.session_identity is not None:
            identity = self.session_identity
            project = session_store.release_project(self.compose)
            _require(
                networks.get(session_store.network_name(project))
                == identity["network"],
                "records_invalid",
            )
            layers.insert(
                0,
                host.Layer(
                    "sessions",
                    project,
                    {session_store.SERVICE: identity["container"]},
                    {session_store.SERVICE: identity["image"]},
                ),
            )
        return layers, networks

    # Checks between steps ------------------------------------------------

    def state_check(self):
        try:
            super().state_check()
        except (
            switch.SwitchError,
            activation.GatewayActivationError,
        ) as error:
            _require(error.args != ("gateway_switch_deadline",), "deadline")
            raise RestartError("runtime_recovery_records_changed") from None
        _require(
            bindings.JOURNAL not in os.listdir(self.store.fd), "switch_open"
        )
        if self.session_identity is not None:
            _same(session_store.recorded(self.compose), self.session_identity)
        for descriptor, path, records in self.fixed:
            private_io.verify_directory(descriptor, path)
            _require(
                set(os.listdir(descriptor)) == set(records), "records_changed"
            )
            for name, value in records.items():
                _same(
                    image_build._record(descriptor, name),
                    value,
                    "records_changed",
                )
        if self.epoch_fd is not None:
            self._check_epoch()

    def _check_epoch(self):
        private_io.verify_directory(self.epoch_fd, self.epoch_path)
        _require(
            set(os.listdir(self.epoch_fd))
            == set(self.epoch_records)
            | ({"probe"} if self.epoch_probe_fd is not None else set()),
            "records_changed",
        )
        for name, value in self.epoch_records.items():
            _same(
                image_build._record(self.epoch_fd, name),
                value,
                "records_changed",
            )
        if self.epoch_probe_fd is None:
            return
        private_io.verify_directory(
            self.epoch_probe_fd, self.epoch_path / "probe"
        )
        _require(
            set(os.listdir(self.epoch_probe_fd))
            == set(self.epoch_probe_records),
            "records_changed",
        )
        for name, raw in self.epoch_probe_records.items():
            _require(
                private_io.read_file(
                    self.epoch_probe_fd, name, mode=0o600, max_bytes=16384
                )
                == raw,
                "records_changed",
            )

    def _epoch_record(self, name, value):
        self.state_check()
        private_io.write_json(
            self.epoch_fd,
            name,
            value,
            max_bytes=image_build.MAX_RECORD_BYTES,
        )
        self.epoch_records[name] = value

    # The recovery --------------------------------------------------------

    def _inspect(self, docker):
        running, others = host.inspect(docker, self.layers, self.networks)
        if self.session_identity is not None:
            web_ids = {
                layer.roles["web"]
                for layer in self.layers
                if "web" in layer.roles and running[layer.roles["web"]]
            }
            session_store.verify_recoverable(
                self.compose,
                docker,
                web_ids,
                self.session_identity,
                running=running[self.session_identity["container"]],
            )
        return running, others

    def recover(self, docker_runner, gpu_runner, http_probe, sleep=None):
        """Start what is stopped, prove everything and record the epoch."""
        if http_probe is None:
            # The command probes the website through the gateway, as
            # switch-gateway does; tests inject a probe instead.
            http_probe = probe_runtime.verify_gateway_from_image
        with _closed():
            _require(callable(http_probe), "http_probe_invalid")
            with ExitStack() as state:
                with ExitStack() as transport:
                    runtime = self._open(transport, self.auth, docker_runner)
                    control = _client(
                        transport, docker_runner, self.deadline, 128
                    )
                    running, others = self._inspect(control)
                    self._begin(state, running, others)
                    started = host.start(
                        control,
                        self.layers,
                        running,
                        time.sleep if sleep is None else sleep,
                    )
                    entries = host.successors(control, self._sealed())
                    with process_identity.successors(entries):
                        acceptance = self._verify(
                            state, runtime, gpu_runner, http_probe
                        )
                return self._complete(started, entries, others, acceptance)

    def _begin(self, state, running, others):
        """Record the run before any container starts."""
        self.state_check()
        self.epoch_name, self.epoch_fd = epoch.open_next(self.store)
        state.callback(os.close, self.epoch_fd)
        self.epoch_path = self.root / epoch.ROOT / self.epoch_name
        self._epoch_record(
            "intent.json",
            {
                **self._identity_fields(),
                "status": "recovery_started",
                "stopped_container_ids": sorted(
                    identifier for identifier, up in running.items() if not up
                ),
                "stopped_unrecorded_projects": others,
                "interrupted_receipt": self.interrupted,
                "superseded_receipts": self.superseded,
            },
        )

    def _identity_fields(self):
        return {
            "schema_version": 1,
            "epoch": self.epoch_name,
            "revision": self.revision,
            "release_project": self.compose["name"],
            "standby_project": None
            if self.standby is None
            else self.standby["release_project"],
            "activation_complete_sha256": self.pointer[
                "activation_complete_sha256"
            ],
        }

    def _sealed(self):
        """Every recorded process-start proof, by layer."""
        proofs = [
            ("inference", self.inference["complete.json"]),
            ("release", self.completed),
        ]
        if self.standby is not None:
            proofs.append(("standby", self.standby_records["complete.json"]))
        proofs.append(("gateway", self.proof))
        return [
            (layer, proof["container_ids"], proof["start_identity_sha256"])
            for layer, proof in proofs
        ]

    def _verify(self, state, runtime, gpu_runner, http_probe):
        """Prove the recovered runtime with the original commands' checks."""
        proof, _native, gateway_compose = self.plan
        role = gateway_runtime.ROLE
        peer = self._standby_peer(runtime)
        built, routed = self._verified_host(
            runtime,
            self.auth,
            proof,
            gpu_runner,
            lambda built: activation._RoutedHost(
                *runtime.host_args,
                gateway_compose=gateway_compose,
                gateway_image=built,
                gateway_proof=proof,
                gateway_id=self.proof["container_ids"][role],
                ingress_id=self.proof["network_ids"][switch.INGRESS],
                private_network_id=self.proof["network_ids"].get(
                    composition.GATEWAY_PROJECT + "_private"
                ),
                release_proof=self._release_proof(),
                peer=peer,
            ),
            private=False,
        )
        _same(routed.last[1], self.proof, "runtime_changed")
        check = self._checker(runtime, self.auth, built)
        check()
        self.state_check()
        accepted = self._release_acceptance(routed)
        accepted["gateway"] = self._gateway_acceptance(
            state, runtime, http_probe
        )
        # The route and catalog are unchanged; one snapshot proves the
        # gateway, both releases and inference again.
        routed.observe()
        _same(routed.last[1], self.proof, "runtime_changed")
        routed.verify_gpu_ownership(self.config, gpu_runner)
        check()
        runtime.verify_client()
        return accepted

    def _standby_peer(self, runtime):
        if self.standby is None:
            return None
        return release_peer.load_recorded(
            self.config,
            self.store,
            runtime.docker,
            self.standby,
            self.standby_binding,
            None,
            identity=self._peer_identity(),
            source_plan=self.auth.source_plan,
            render=runtime.render,
        )

    def _release_acceptance(self, routed):
        """Warm the models, then search twice through R; S must be ready."""
        release._accept_probe(
            SimpleNamespace(
                host=routed,
                identity={
                    key: self.pointer[key]
                    for key in ("bundle_id", "manifest_sha256")
                },
            ),
            self.revision,
            {"container_ids": self.completed["container_ids"]},
        )
        accepted = {
            "model_warmup_verified": True,
            "readiness_verified": True,
            "two_turn_search_verified": True,
            "session_reset_verified": True,
            "standby_readiness_verified": None,
        }
        if self.standby is not None:
            standby = self.standby_records["complete.json"]
            try:
                probe = release_probe.verify_private_release(
                    routed.docker,
                    standby["container_ids"],
                    revision=standby["revision"],
                    bundle_id=standby["bundle_id"],
                    manifest_sha256=standby["manifest_sha256"],
                    search=False,
                )
            except release_probe.ReleaseProbeError:
                raise RestartError(
                    "runtime_recovery_standby_not_ready"
                ) from None
            _require(
                probe.get("status") == "ready"
                and probe.get("readiness_verified") is True,
                "standby_not_ready",
            )
            accepted["standby_readiness_verified"] = True
        self.state_check()
        return accepted

    def _gateway_acceptance(self, state, runtime, http_probe):
        """Search through the gateway; the probe's receipts join the epoch."""
        self.epoch_probe_fd = private_io.open_child_directory(
            self.epoch_fd, "probe", create=True
        )
        state.callback(os.close, self.epoch_probe_fd)
        self.state_check()
        acceptance, self.epoch_probe_records = activation._accept(
            http_probe,
            runtime,
            self.auth,
            {
                "revision": self.revision,
                "bundle_id": self.pointer["bundle_id"],
                "manifest_sha256": self.pointer["manifest_sha256"],
                "probe_run_id": uuid.uuid4().hex,
            },
            self.epoch_probe_fd,
            self.epoch_path / "probe",
        )
        self.state_check()
        return acceptance

    def _complete(self, started, entries, others, accepted):
        """Publish the epoch once every authority is still the one read."""
        _same(
            query.read_authority(self.context),
            self.auth.catalog,
            "records_changed",
        )
        _same(
            credentials.read_api_key_authority(self.config, self.store),
            self.auth.key,
            "records_changed",
        )
        gateway_acceptance = accepted.pop("gateway")
        self._epoch_record(
            "complete.json",
            {
                **self._identity_fields(),
                "status": "runtime_recovered",
                "intent_sha256": execution.digest_record(
                    self.epoch_records["intent.json"]
                ),
                "successors": entries,
                "release_acceptance": accepted,
                "gateway_acceptance": gateway_acceptance,
                "runtime_verified": True,
                "active_changed": False,
            },
        )
        self.state_check()
        # Later commands read the epoch with this reader.
        epoch.read(self.store, self.epoch_name)
        return {
            **self._identity_fields(),
            "status": "runtime_recovered",
            "started_container_ids": started,
            "recovered_layers": [entry["layer"] for entry in entries],
            "stopped_unrecorded_projects": others,
            "superseded_receipts": self.superseded,
            "runtime_verified": True,
            "active_changed": False,
        }
