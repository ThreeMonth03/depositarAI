"""First gateway activation only; failed intents require explicit recovery.

The product lifecycle owns its lock; this facade additionally holds the catalog
lock. Completed private CPU3 acceptance is mandatory before any mutation. The
routed host preserves unfiltered catalog/GPU networks and proves the website
and ingress peers. An active pointer is published last, after real loopback
search/reset acceptance and a fresh proof. No retry, rollback or adoption
exists.
"""

from __future__ import annotations

from contextlib import ExitStack, nullcontext
import copy
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from types import SimpleNamespace
import uuid

from search.operations.catalog import execution, query
from search.operations.config import ProductConfig
from search.operations.deployment import composition, credentials
from search.operations.deployment.images import authority as image_evidence
from search.operations.deployment.gateway import (
    preparation as gateway,
    probe_runtime as gateway_probe_runtime,
    runtime as gateway_runtime,
)
from search.operations.deployment import inference
from search.operations.deployment.images import build as image_build
from search.operations.deployment.public_entry import preflight
from search.operations.deployment.release import (
    controller as release,
    probe as release_probe,
)
from search.operations.deployment import runtime_docker, source_bundle
from search.operations.shared import network_pool, private_io
from search.operations.shared import phase_timer
from search.operations.state import StateStore


TOTAL_SECONDS = runtime_docker.TOTAL_SECONDS + 600
MAX_COMMANDS = 128
# Before the first singleton inventory there are 35 native calls: initial
# image/daemon proof 14, two private host snapshots 8, authority refresh 13.
# Remaining: singleton inventory 2, config/recheck/up/inventory/network 7,
# bootstrap snapshot 8, nginx test/test/reload 3, private probe 12, two routed
# query snapshots 16, authority refresh 13, and final routed snapshot 8.
# A native public listener adds one local contract probe.
REMAINING_COMMANDS = 70
PROBE_FILES = {"intent.json", "container.json", "complete.json"}
ACTIVATION_FILES = {
    "intent.json",
    "compose.json",
    "created.json",
    "routed.json",
    "complete.json",
    "probe",
}
BOOTSTRAP = b"""worker_processes 1;
pid /tmp/nginx.pid;
error_log /dev/stderr crit;
events { worker_connections 128; }
http {
    access_log off;
    server_tokens off;
    client_body_temp_path /tmp/client;
    proxy_temp_path /tmp/proxy;
    fastcgi_temp_path /tmp/fastcgi;
    uwsgi_temp_path /tmp/uwsgi;
    scgi_temp_path /tmp/scgi;
    server {
        listen 8080;
        location = /healthz { return 200; }
        location / { return 503; }
    }
}
"""


def bootstrap_route(native_public):
    if native_public:
        return BOOTSTRAP.replace(b"listen 8080;", b"listen 127.0.0.1:8080;")
    return BOOTSTRAP


# Closed codes the CLI may report; a test keeps this in step with every
# literal passed to _require/_same.
ERROR_CODES = frozenset(
    {"gateway_activation_failed"}
    | {
        "gateway_activation_" + code
        for code in (
            "active_route_changed",
            "candidate_changed",
            "client_changed",
            "command_budget",
            "compose_interpolation_forbidden",
            "created_inventory_changed",
            "created_network_invalid",
            "daemon_unsupported",
            "deadline",
            "evidence_changed",
            "existing_active_not_adopted",
            "existing_gateway_not_adopted",
            "gateway_image_changed",
            "gateway_inventory_changed",
            "gateway_snapshot_changed",
            "http_acceptance_blocked",
            "http_contract_invalid",
            "http_probe_invalid",
            "identity_collision",
            "partial_state_recovery_required",
            "prepared_candidate_required",
            "private_lease_required",
            "private_release_changed",
            "public_contract_changed",
            "probe_changed",
            "probe_receipts_invalid",
            "product_state_invalid",
            "release_changed",
            "runtime_changed_during_acceptance",
            "state_changed",
        )
    }
)


class GatewayActivationError(ValueError):
    """Closed activation failures; retained intent never implies success."""


def _require(condition, code):
    if not condition:
        raise GatewayActivationError("gateway_activation_" + code)


def _same(left, right, code="evidence_changed"):
    _require(private_io.canonical(left) == private_io.canonical(right), code)


class _RoutedHost(release._Host):
    """Extend the existing host snapshot with one separately sealed gateway.

    The bulk collector reads the gateway with the other projects and keeps
    unfiltered network membership for the inherited lease validation.
    """

    def __init__(
        self,
        *args,
        gateway_compose,
        gateway_image,
        gateway_proof,
        gateway_id,
        ingress_id,
        release_proof,
        peer=None,
        gateway_starting=False,
        private_network_id=None,
    ):
        super().__init__(*args, peer=peer)
        self.gateway_compose, self.gateway_image = (
            gateway_compose,
            gateway_image,
        )
        self.gateway_proof, self.gateway_id = gateway_proof, gateway_id
        self.ingress_id, self.release_proof = ingress_id, release_proof
        self.private_network_id = private_network_id
        # See gateway_runtime.validate_runtime; a switch clears it after
        # its first snapshot.
        self.gateway_starting = gateway_starting

    def collect(self, *, clients):
        _require(
            clients is True and self.lease is not None,
            "private_lease_required",
        )
        expected = _gateway_network_ids(
            self.gateway_compose, self.ingress_id, self.private_network_id
        )
        try:
            return self._collect_batched(expected)
        except (
            GatewayActivationError,
            runtime_docker.InferenceError,
            release.ReleaseError,
            image_build.ImageBuildError,
            TypeError,
        ) as error:
            if isinstance(error, runtime_docker.InferenceError) and str(
                error
            ) not in {
                "inference_command_failed",
                "inference_container_inventory_invalid",
                "inference_network_inventory_invalid",
            }:
                raise
            # Replay the original reads for their diagnostics. A later
            # healthy response cannot make the failed snapshot authoritative.
            self._check_separate_snapshot(expected)
            if isinstance(error, GatewayActivationError):
                raise
            _require(False, "gateway_snapshot_changed")

    def _collect_batched(self, expected):
        projects = self._expected_projects(clients=True)
        _require(
            composition.GATEWAY_PROJECT not in projects
            and set(expected).isdisjoint(set().union(*projects.values())),
            "gateway_snapshot_changed",
        )
        projects[composition.GATEWAY_PROJECT] = set(expected)
        groups, networks = self._collect_projects(
            projects, self._check_routed_inventory
        )
        _require(
            all(
                identifier in (None, networks[name].get("Id"))
                for name, identifier in expected.items()
            ),
            "gateway_snapshot_changed",
        )
        groups[self.compose["name"]].extend(
            groups.pop(composition.GATEWAY_PROJECT)
        )
        return groups, networks

    def _check_routed_inventory(self, project, inventory, expected_networks):
        if project != composition.GATEWAY_PROJECT:
            self._check_inventory(project, inventory, expected_networks)
            return
        _require(
            inventory == ([self.gateway_id], expected_networks),
            "gateway_inventory_changed",
        )

    def _check_separate_snapshot(self, expected):
        groups, networks = super().collect(clients=True)
        ids, names = runtime_docker.project_inventory(
            self.docker, composition.GATEWAY_PROJECT
        )
        self._check_routed_inventory(
            composition.GATEWAY_PROJECT, (ids, names), set(expected)
        )
        _require(
            self.gateway_id
            not in {row["Id"] for group in groups.values() for row in group},
            "identity_collision",
        )
        rows = image_build._json(
            self.docker.call(["inspect", self.gateway_id])
        )
        gateway_networks = _inspect_gateway_networks(self.docker, expected)
        _require(
            type(rows) is list
            and len(rows) == 1
            and type(rows[0]) is dict
            and rows[0].get("Id") == self.gateway_id
            and not set(expected) & networks.keys()
            and gateway_networks is not None,
            "gateway_snapshot_changed",
        )

    def _validate_release(
        self, clients, networks, catalog_network, *, shared_clients=None
    ):
        names = {
            spec["name"] for spec in self.gateway_compose["networks"].values()
        }
        return gateway_runtime.validate_runtime(
            self.compose,
            self.images,
            clients,
            [networks[name] for name in sorted(names)],
            self.lease,
            gateway_compose=self.gateway_compose,
            gateway_image=self.gateway_image,
            gateway_image_proof=self.gateway_proof,
            gateway_container_id=self.gateway_id,
            ingress_network_id=self.ingress_id,
            release_proof=self.release_proof,
            catalog_identity=self.authority["catalog_identity"],
            image_proof=self.image_proof,
            image_environment=self.images["conversation-api"]["Config"]["Env"],
            catalog_network=catalog_network,
            shared_clients=shared_clients,
            gateway_starting=self.gateway_starting,
            private_network_id=self.private_network_id,
        )


def _http_report(value, *, revision, bundle_id, manifest_sha256, run_id):
    expected = {
        "schema_version": 1,
        "revision": revision,
        "bundle_id": bundle_id,
        "manifest_sha256": manifest_sha256,
        "status": "ready",
        "code": "ready",
        "gateway_http_verified": True,
        "model_warmup_verified": False,
        "readiness_verified": False,
        "private_release_acceptance_required": True,
        "gateway_runtime_validation_required": True,
        "confers_runtime_authority": False,
        "active_changed": False,
        "search_quality_verified": False,
    }
    _require(
        type(value) is dict
        and set(value) == set(expected) | {"website", "probe_runtime"},
        "http_contract_invalid",
    )
    _same(
        {key: value[key] for key in expected},
        expected,
        "http_contract_invalid",
    )
    runtime = value["probe_runtime"]
    _require(
        type(runtime) is dict
        and set(runtime)
        == {
            "container_id",
            "run_id",
            "helper_removed_verified",
            "host_network_verified",
        }
        and type(runtime.get("container_id")) is str
        and re.fullmatch(r"[0-9a-f]{64}", runtime["container_id"]) is not None,
        "http_contract_invalid",
    )
    _same(
        runtime,
        {
            "container_id": runtime["container_id"],
            "run_id": run_id,
            "helper_removed_verified": True,
            "host_network_verified": True,
        },
        "http_contract_invalid",
    )
    website = release_probe._web(
        value["website"], revision, bundle_id, manifest_sha256
    )
    _require(website["code"] == "ready", "http_acceptance_blocked")
    return copy.deepcopy(value)


def _probe_records(fd, path, report, *, image_id):
    """Bind the native callback to its exact successful retained receipts."""
    private_io.verify_directory(fd, path)
    _require(set(os.listdir(fd)) == PROBE_FILES, "probe_receipts_invalid")
    runtime = report["probe_runtime"]
    identity = {
        "schema_version": 1,
        **{
            key: report[key]
            for key in ("revision", "bundle_id", "manifest_sha256")
        },
        "run_id": runtime["run_id"],
        "image_id": image_id,
        "container_name": "depositar-ai-gateway-probe-" + runtime["run_id"],
        "probe_sha256": hashlib.sha256(
            gateway_probe_runtime.SCRIPT.encode()
        ).hexdigest(),
        "confers_runtime_authority": False,
        "active_changed": False,
    }
    values = {
        "intent.json": {**identity, "status": "probe_started"},
        "container.json": {
            **identity,
            "status": "probe_created",
            "container_id": runtime["container_id"],
        },
        "complete.json": {
            **identity,
            "status": "probe_complete",
            "report": report,
        },
    }
    records = {
        name: private_io.canonical(value) for name, value in values.items()
    }
    for name, raw in records.items():
        _require(
            private_io.read_file(fd, name, mode=0o600, max_bytes=16384) == raw,
            "probe_receipts_invalid",
        )
    return records


def activate_gateway(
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
    """Activate the explicitly prepared, absent singleton once; never retry."""
    try:
        _require(
            isinstance(config, ProductConfig)
            and isinstance(store, StateStore)
            and store.root == config.state_root
            and os.geteuid() != 0,
            "product_state_invalid",
        )
        deadline = time.monotonic() + TOTAL_SECONDS
        _require(
            "active.json" not in os.listdir(store.fd),
            "existing_active_not_adopted",
        )
        with ExitStack() as initial:
            descriptor = private_io.open_child_directory(store.fd, "gateway")
            initial.callback(os.close, descriptor)
            _require(
                set(os.listdir(descriptor)) == gateway.FILES,
                "partial_state_recovery_required",
            )
            routes = private_io.open_child_directory(descriptor, "routes")
            initial.callback(os.close, routes)
            _require(
                set(os.listdir(routes)) == gateway.ROUTES,
                "partial_state_recovery_required",
            )
        # _activate verifies the runtime itself; only the sealed records of
        # the preparation are rechecked here.
        prepared = gateway.read_prepared_gateway(
            config,
            store,
            revision,
            catalog_plan,
            repo_root=repo_root,
            source_runner=source_runner,
        )
        _require(
            prepared.get("preparation_reused") is True,
            "prepared_candidate_required",
        )
        context = execution.load_context(
            config,
            catalog_plan,
            repo_root=Path(repo_root),
            runner=catalog_runner,
        )
        with execution.operation_lock(context):
            return _activate(
                config,
                store,
                revision,
                context,
                Path(repo_root),
                prepared,
                deadline,
                source_runner,
                docker_runner,
                gpu_runner,
                gateway_probe_runtime.verify_gateway_from_image
                if http_probe is None
                else http_probe,
            )
    except (GatewayActivationError, network_pool.NetworkPoolError):
        raise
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
        raise GatewayActivationError("gateway_activation_failed") from None


def _verify_activation_epoch(
    root, activation_fd, activation_records, probe_fd, probe_records
):
    """
    Verify this activation epoch's borrowed directories and frozen receipts.
    """
    if activation_fd is not None:
        private_io.verify_directory(activation_fd, root / "activation")
        _require(
            set(os.listdir(activation_fd))
            == set(activation_records)
            | ({"probe"} if probe_fd is not None else set()),
            "state_changed",
        )
        for filename, value in activation_records.items():
            _same(image_build._record(activation_fd, filename), value)
    if probe_fd is not None:
        private_io.verify_directory(probe_fd, root / "activation/probe")
        _require(
            set(os.listdir(probe_fd)) == set(probe_records),
            "probe_changed",
        )
        for filename, raw in probe_records.items():
            _require(
                private_io.read_file(
                    probe_fd, filename, mode=0o600, max_bytes=16384
                )
                == raw,
                "probe_changed",
            )


@phase_timer.timed("gateway_images")
def _gateway_image(docker, source_plan, proof, revision):
    """Refresh both immutable-image and revision-tag proofs."""
    image = docker.inspect(proof["image_id"])
    for row in (
        image,
        docker.inspect(image_build.TAGS[gateway_runtime.ROLE] + revision),
    ):
        _same(
            source_bundle.validate_built_image(
                source_plan,
                gateway_runtime.ROLE,
                proof["image_id"],
                row,
            ),
            proof,
            "gateway_image_changed",
        )
    return image


def verify_public_images(images, release_compose, gateway, built):
    """Check the target images against the native public binding."""
    profile = release_compose["x-depositar-plan"].get("native_public")
    service = gateway["services"][gateway_runtime.ROLE]
    _require(
        gateway_runtime.public_contract_supported(service, built["Config"]),
        "public_contract_changed",
    )
    if profile is not None:
        web = release_compose["services"]["web"]
        image = images["web"]["Config"]
        _require(
            image.get("Labels", {}).get(composition.NATIVE_PUBLIC_LABEL)
            == composition.NATIVE_PUBLIC_VERSION
            and web["environment"].get("WEB_NATIVE_PUBLIC_ORIGIN")
            == profile["origin"],
            "public_contract_changed",
        )
    return profile


def verify_public_target(runtime, release_compose, gateway, built):
    """Check the target and running APISIX before routing changes."""
    profile = verify_public_images(
        runtime.images, release_compose, gateway, built
    )
    try:
        return preflight.compatible_running_entry(runtime.docker.call, profile)
    except preflight.PublicEntryPreflightError:
        _require(False, "public_contract_changed")


def verify_public_generations(docker, profile, entry, target):
    if profile is not None:
        try:
            preflight.verify_native_generations(
                docker.call, profile, entry, target
            )
        except (
            preflight.PublicEntryPreflightError,
            runtime_docker.InferenceError,
        ):
            _require(False, "public_contract_changed")


def verify_public_route(docker, profile, gateway_id):
    if profile is not None:
        try:
            preflight.probe_native_gateway(docker.call, gateway_id, profile)
        except preflight.PublicEntryPreflightError:
            _require(False, "public_contract_changed")


def compose_prefix(directory, file):
    """The gateway project's Compose arguments.

    :param file: the compose file, or ``"-"`` to read it from standard
        input.
    """
    return [
        "compose",
        "--env-file",
        "/dev/null",
        "--project-directory",
        str(directory),
        "--project-name",
        composition.GATEWAY_PROJECT,
        "--file",
        str(file),
    ]


def _gateway_network_ids(gateway, ingress_id, private_network_id):
    ids = {composition.GATEWAY_INGRESS: ingress_id}
    if gateway is not None and "private" in gateway["networks"]:
        ids[gateway["networks"]["private"]["name"]] = private_network_id
    return ids


def _inspect_gateway_networks(docker, expected):
    rows = image_build._json(docker.call(["network", "inspect", *expected]))
    if not (
        type(rows) is list
        and len(rows) == len(expected)
        and all(
            type(row) is dict
            and row.get("Name") in expected
            and expected[row["Name"]] in (None, row.get("Id"))
            for row in rows
        )
        and {row["Name"] for row in rows} == set(expected)
    ):
        return None
    by_name = {row["Name"]: row for row in rows}
    return [by_name[name] for name in expected]


@phase_timer.timed("gateway_start")
def _start_gateway(
    docker,
    root,
    state_check,
    *,
    ingress_id=None,
    private_network_id=None,
    gateway=None,
    validated=False,
    wait=True,
    provision=False,
    reserved=(),
):
    """
    Start the bootstrap gateway and admit its exact container and network.

    A switch keeps the ingress network of the gateway it removed; pass its
    ID so that network, and nothing else, may already exist.

    :param validated: Compose already validated the same file bytes, which
        ``state_check`` holds unchanged.
    :param wait: wait for Docker to report the gateway healthy; without
        it, the caller must prove the gateway ready itself.
    """
    prefix = compose_prefix(
        root / "activation", root / "activation/compose.json"
    )
    if not validated:
        docker.call([*prefix, "config", "--quiet"])
        state_check()
    expected = _gateway_network_ids(gateway, ingress_id, private_network_id)
    existing = runtime_docker.project_inventory(
        docker, composition.GATEWAY_PROJECT
    )
    _require(
        existing == ([], set() if ingress_id is None else set(expected)),
        "existing_gateway_not_adopted",
    )
    network_context = (
        network_pool.provision(docker.call, gateway, reserved=reserved)
        if provision
        else nullcontext()
    )
    with network_context, phase_timer.phase("gateway_compose_up"):
        docker.call(
            [
                *prefix,
                "up",
                "--detach",
                "--no-build",
                "--pull",
                "never",
                *(["--wait", "--wait-timeout", "120"] if wait else []),
                gateway_runtime.ROLE,
            ],
            timeout=150,
        )
    ids, names = runtime_docker.project_inventory(
        docker, composition.GATEWAY_PROJECT
    )
    _require(
        len(ids) == 1 and names == set(expected),
        "created_inventory_changed",
    )
    network = _inspect_gateway_networks(docker, expected)
    _require(network is not None, "created_network_invalid")
    return ids, network


def _read_release_authorities(
    config,
    store,
    context,
    repo,
    revision,
    source_runner,
    *,
    own_images=False,
    credential_config=None,
):
    """Read the target catalog, credentials, source and sealed build.

    ``own_images`` reads the release's own image build instead of the latest
    candidate, for a switch back to the previous release.
    """
    catalog = query.read_authority(context)
    key = credentials.read_api_key_authority(
        credential_config or config, store
    )
    source_plan = source_bundle.committed_source_plan(
        repo, revision, runner=source_runner
    )
    images = image_evidence.read_completed_images(
        config, store, source_plan, own=own_images
    )
    return SimpleNamespace(
        catalog=catalog,
        key=key,
        source_plan=source_plan,
        images=images,
        own_images=own_images,
    )


def _read_authorities(
    config, store, context, repo, revision, source_runner, *, own_images=False
):
    """Read the release and reusable inference authorities for routing."""
    auth = _read_release_authorities(
        config,
        store,
        context,
        repo,
        revision,
        source_runner,
        own_images=own_images,
    )
    inference_plan = composition._inference(
        config,
        revision,
        os.geteuid(),
        os.getegid(),
        inference_source_sha256=auth.source_plan["services"]["reranker"][
            "source_sha256"
        ],
    )
    auth.gpu = inference._authority(
        config, store, auth.source_plan, inference_plan
    )
    return auth


def _docker_client(transport, docker_runner, deadline, max_commands):
    client = Path(
        transport.enter_context(
            tempfile.TemporaryDirectory(
                prefix="depositar-gateway-activation-client-"
            )
        )
    )
    client_fd = private_io.open_directory(client)
    transport.callback(os.close, client_fd)

    def verify_client():
        private_io.verify_directory(client_fd, client)
        _require(not os.listdir(client_fd), "client_changed")

    docker = runtime_docker.Docker(
        client,
        docker_runner,
        deadline=deadline,
        max_commands=max_commands,
        verify_client=verify_client,
    )
    return docker, verify_client


@phase_timer.timed("gateway_runtime_inputs")
def _open_runtime(
    transport,
    config,
    store,
    context,
    revision,
    auth,
    compose,
    *,
    docker_runner,
    deadline,
):
    """Open the private Docker client and seal every image it relies on."""
    models, verify_models = transport.enter_context(
        inference._verified_models(
            config, deadline=deadline, include_embedding=True
        )
    )
    docker, verify_client = _docker_client(
        transport, docker_runner, deadline, MAX_COMMANDS
    )
    _require(
        image_build._json(
            docker.call(["info", "--format", "{{json .OSType}}"])
        )
        == "linux",
        "daemon_unsupported",
    )
    gpu_images = inference._images(docker, auth.source_plan, auth.gpu)
    images = release._images(docker, auth.source_plan, auth.images)
    images["filtered-embedding"] = gpu_images["scope-model"]
    catalog_images = execution.load_images(context)
    catalog_inspections = {
        role: docker.inspect(item["image_id"])
        for role, item in catalog_images.items()
    }

    def render(source_revision, plan=None):
        plan = context["plan"] if plan is None else plan
        return composition.render_composition(
            config,
            plan,
            composition.QueryBindingPaths.for_catalog(config, plan),
            source_revision,
            uid=os.geteuid(),
            gid=os.getegid(),
            inference_source_sha256=auth.source_plan["services"]["reranker"][
                "source_sha256"
            ],
        )

    gpu_compose = copy.deepcopy(render(revision)["inference"])
    for role, image in gpu_images.items():
        gpu_compose["services"][role]["image"] = image["Id"]
    gpu_identity = inference._runtime_identity(
        gpu_compose,
        {role: models[role] for role in ("api", "reranker")},
        auth.gpu,
        gpu_images,
    )
    verify_inference = release._sealed_inference(
        transport, config, store, gpu_compose, gpu_identity
    )
    return SimpleNamespace(
        docker=docker,
        verify_client=verify_client,
        verify_models=verify_models,
        render=render,
        gpu_images=gpu_images,
        images=images,
        catalog_images=catalog_images,
        catalog_inspections=catalog_inspections,
        gpu_compose=gpu_compose,
        host_args=(
            docker,
            context,
            auth.catalog,
            catalog_images,
            catalog_inspections,
            gpu_compose,
            gpu_images,
            verify_inference,
            compose,
            images,
            auth.images["images"]["conversation-api"],
        ),
    )


@phase_timer.timed("gateway_authority_recheck")
def _check_authorities(config, store, context, revision, auth, runtime, built):
    """Every authority and image must still be the one first read."""
    proof = auth.images["images"][gateway_runtime.ROLE]
    docker = runtime.docker
    runtime.verify_models()
    _same(query.read_authority(context), auth.catalog)
    _same(credentials.read_api_key_authority(config, store), auth.key)
    _same(
        image_evidence.read_completed_images(
            config, store, auth.source_plan, own=auth.own_images
        ),
        auth.images,
    )
    _same(execution.load_images(context), runtime.catalog_images)
    _same(
        # Reopen the inference slot's original build. Its revision can
        # equal the rollback checkout while the image candidate names the
        # newer release.
        inference._authority(
            config, store, auth.source_plan, runtime.gpu_compose
        ),
        auth.gpu,
    )
    _same(
        inference._images(docker, auth.source_plan, auth.gpu),
        runtime.gpu_images,
    )
    _same(
        release._images(docker, auth.source_plan, auth.images),
        {role: runtime.images[role] for role in ("web", "conversation-api")},
    )
    _same(
        {
            role: docker.inspect(item["image_id"])
            for role, item in runtime.catalog_images.items()
        },
        runtime.catalog_inspections,
    )
    _same(_gateway_image(docker, auth.source_plan, proof, revision), built)


def _identity(revision, compose, context, auth, preparation, native, route):
    """The activation receipt identity shared by every activation record."""
    bootstrap = bootstrap_route("private" in native["networks"])
    return {
        "schema_version": 1,
        "revision": revision,
        "project": composition.GATEWAY_PROJECT,
        "release_project": compose["name"],
        "bundle_id": context["bundle"].bundle_id,
        "manifest_sha256": context["plan"]["manifest_sha256"],
        "source_manifest_sha256": auth.images["source_manifest_sha256"],
        "prepared_sha256": execution.digest_record(
            preparation["prepared.json"]
        ),
        "native_compose_sha256": execution.digest_record(native),
        "bootstrap_sha256": hashlib.sha256(bootstrap).hexdigest(),
        "route_sha256": hashlib.sha256(route).hexdigest(),
    }


@phase_timer.timed("gateway_route")
def _route(docker, gateway_id, routes_fd, candidate, state_check, routes):
    """Test the candidate, publish it as active.conf and reload Nginx.

    ``routes["active"]`` tracks the published bytes for ``state_check``.
    """
    docker.call(
        [
            "exec",
            gateway_id,
            "nginx",
            "-t",
            "-c",
            "/etc/nginx/routes/candidate.conf",
        ]
    )
    state_check()
    private_io.write_file(
        routes_fd,
        "active.conf",
        candidate,
        replace=True,
        max_bytes=gateway.MAX_ROUTE_BYTES,
    )
    routes["active"] = candidate
    state_check()
    docker.call(
        [
            "exec",
            gateway_id,
            "nginx",
            "-t",
            "-c",
            "/etc/nginx/routes/active.conf",
        ]
    )
    state_check()
    with phase_timer.phase("gateway_reload"):
        docker.call(
            [
                "exec",
                gateway_id,
                "nginx",
                "-s",
                "reload",
                "-c",
                "/etc/nginx/routes/active.conf",
            ]
        )


def _accept(http_probe, runtime, auth, identity, probe_fd, probe_path):
    """Search through the loopback port and seal the probe receipts."""
    with phase_timer.phase("http_probe"):
        probed = http_probe(
            runtime.docker,
            source_plan=auth.source_plan,
            image_inspection=runtime.images["web"],
            image_proof=auth.images["images"]["web"],
            revision=identity["revision"],
            bundle_id=identity["bundle_id"],
            manifest_sha256=identity["manifest_sha256"],
            directory_fd=probe_fd,
            directory_path=probe_path,
            run_id=identity["probe_run_id"],
        )
    acceptance = _http_report(
        probed,
        revision=identity["revision"],
        bundle_id=identity["bundle_id"],
        manifest_sha256=identity["manifest_sha256"],
        run_id=identity["probe_run_id"],
    )
    records = _probe_records(
        probe_fd,
        probe_path,
        acceptance,
        image_id=auth.images["images"]["web"]["image_id"],
    )
    return acceptance, records


def _completion(identity, routed_proof, acceptance):
    return {
        **identity,
        "status": "gateway_active",
        "proof": routed_proof,
        "http_acceptance": acceptance,
        "runtime_verified": True,
        "gateway_verified": True,
        "loopback_verified": True,
        "two_turn_search_verified": True,
        "session_reset_verified": True,
        "ports_published": True,
        "private_release_acceptance_verified": True,
        "search_quality_verified": False,
        "activation_performed": True,
        "confers_runtime_authority": True,
    }


def _pointer(identity, result):
    return {
        "schema_version": 1,
        "status": "gateway_active",
        "revision": identity["revision"],
        "project": composition.GATEWAY_PROJECT,
        "release_project": identity["release_project"],
        "bundle_id": identity["bundle_id"],
        "manifest_sha256": identity["manifest_sha256"],
        "activation_complete_sha256": execution.digest_record(result),
        "active_changed": True,
    }


def _activate(
    config,
    store,
    revision,
    context,
    repo,
    prepared,
    deadline,
    source_runner,
    docker_runner,
    gpu_runner,
    http_probe,
):
    _require(callable(http_probe), "http_probe_invalid")
    auth = _read_authorities(
        config, store, context, repo, revision, source_runner
    )
    root = config.state_root / "gateway"
    with ExitStack() as state:
        gateway_fd = private_io.open_child_directory(store.fd, "gateway")
        state.callback(os.close, gateway_fd)
        routes_fd = private_io.open_child_directory(gateway_fd, "routes")
        state.callback(os.close, routes_fd)
        preparation = {
            name: image_build._record(gateway_fd, name)
            for name in gateway.FILES - {"routes"}
        }
        _same(
            preparation["prepared.json"],
            {
                key: value
                for key, value in prepared.items()
                if key not in {"preparation_reused", "binding"}
            },
        )
        gateway_compose = preparation["compose.json"]
        candidate = private_io.read_file(
            routes_fd,
            "candidate.conf",
            mode=0o600,
            max_bytes=gateway.MAX_ROUTE_BYTES,
        )
        _same(hashlib.sha256(candidate).hexdigest(), prepared["route_sha256"])
        parents = private_io.open_child_directory(store.fd, "releases")
        state.callback(os.close, parents)
        name = prepared["release_project"].removeprefix("depositar-ai-")
        slot = private_io.open_child_directory(parents, name)
        state.callback(os.close, slot)
        records = {
            filename: image_build._record(slot, filename)
            for filename in release.FILES
        }
        completed, lease, compose = (
            records["complete.json"],
            records["lease.json"],
            records["compose.json"],
        )
        _same(
            execution.digest_record(completed),
            prepared["release_complete_sha256"],
        )
        _same(execution.digest_record(lease), prepared["release_lease_sha256"])
        _same(
            auth.images["source_manifest_sha256"],
            prepared["source_manifest_sha256"],
        )
        proof = auth.images["images"][gateway_runtime.ROLE]
        _same(proof, prepared["gateway_image_proof"])
        gateway_runtime._plan(gateway_compose, compose, lease, proof)
        native = {
            field: copy.deepcopy(gateway_compose[field])
            for field in ("name", "services", "networks")
        }
        _require(
            b"$" not in private_io.canonical(native),
            "compose_interpolation_forbidden",
        )
        activation_fd = None
        probe_fd = None
        probe_records = {}
        activation_records = {}
        routes = {"active": None}

        @phase_timer.timed("gateway_state_check")
        def state_check():
            inference._source_revision(repo, revision, source_runner)
            store._check_directory()
            _require(
                "active.json" not in os.listdir(store.fd),
                "existing_active_not_adopted",
            )
            private_io.verify_directory(
                parents, config.state_root / "releases"
            )
            private_io.verify_directory(
                slot, config.state_root / "releases" / name
            )
            _require(set(os.listdir(slot)) == release.FILES, "release_changed")
            for filename, value in records.items():
                _same(image_build._record(slot, filename), value)
            _same(store.read("release-candidate.json"), completed)
            private_io.verify_directory(gateway_fd, root)
            private_io.verify_directory(routes_fd, root / "routes")
            _require(
                set(os.listdir(gateway_fd))
                == gateway.FILES
                | ({"activation"} if activation_fd is not None else set()),
                "state_changed",
            )
            for filename, value in preparation.items():
                _same(image_build._record(gateway_fd, filename), value)
            _verify_activation_epoch(
                root,
                activation_fd,
                activation_records,
                probe_fd,
                probe_records,
            )
            _verify_routes(routes_fd, candidate, routes["active"])
            _require(time.monotonic() < deadline, "deadline")

        def publish(filename, value):
            state_check()
            private_io.write_json(
                activation_fd,
                filename,
                value,
                max_bytes=image_build.MAX_RECORD_BYTES,
            )
            activation_records[filename] = value

        with ExitStack() as transport:
            runtime = _open_runtime(
                transport,
                config,
                store,
                context,
                revision,
                auth,
                compose,
                docker_runner=docker_runner,
                deadline=deadline,
            )
            docker = runtime.docker
            host = release._Host(*runtime.host_args)
            host.lease = lease

            built = _gateway_image(docker, auth.source_plan, proof, revision)
            entry = verify_public_target(runtime, compose, native, built)
            _same(
                query.verify_authority(context, observe_runtime=host.observe),
                auth.catalog,
            )
            private_proof = host.last[1]
            verify_public_generations(
                docker,
                compose["x-depositar-plan"].get("native_public"),
                entry,
                private_proof["container_ids"]["web"],
            )
            _same(
                {field: completed[field] for field in private_proof},
                private_proof,
                "private_release_changed",
            )
            host.verify_gpu_ownership(config, gpu_runner)

            def authority_check():
                _check_authorities(
                    config, store, context, revision, auth, runtime, built
                )

            authority_check()
            state_check()
            _require(
                not any(
                    runtime_docker.project_inventory(
                        docker, composition.GATEWAY_PROJECT
                    )
                ),
                "existing_gateway_not_adopted",
            )
            reserved = network_pool.ingress_reservations(config)
            network_pool.preflight(docker.call, native, reserved=reserved)
            _require(
                type(docker.calls) is int
                and docker.max_commands == MAX_COMMANDS
                and docker.max_commands - docker.calls >= REMAINING_COMMANDS,
                "command_budget",
            )
            identity = {
                **_identity(
                    revision,
                    compose,
                    context,
                    auth,
                    preparation,
                    native,
                    candidate,
                ),
                "private_release_proof_sha256": execution.digest_record(
                    private_proof
                ),
                "probe_run_id": uuid.uuid4().hex,
                "active_changed": False,
                "confers_runtime_authority": False,
            }
            activation_fd = private_io.open_child_directory(
                gateway_fd, "activation", create=True
            )
            state.callback(os.close, activation_fd)
            publish("intent.json", identity)
            publish("compose.json", native)
            state_check()
            bootstrap = bootstrap_route("private" in native["networks"])
            private_io.write_file(
                routes_fd,
                "active.conf",
                bootstrap,
                max_bytes=gateway.MAX_ROUTE_BYTES,
            )
            routes["active"] = bootstrap
            state_check()
            ids, network = _start_gateway(
                docker,
                root,
                state_check,
                gateway=native,
                provision=True,
                reserved=reserved,
            )
            routed = _RoutedHost(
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
            )
            routed.lease = lease
            routed.observe()
            routed_proof = routed.last[1]
            publish(
                "created.json",
                {
                    **identity,
                    "status": "bootstrap_running",
                    "proof": routed_proof,
                },
            )
            state_check()
            _route(docker, ids[0], routes_fd, candidate, state_check, routes)
            publish(
                "routed.json",
                {
                    **identity,
                    "status": "route_reloaded",
                    "created_sha256": execution.digest_record(
                        activation_records["created.json"]
                    ),
                },
            )
            probe_fd = private_io.open_child_directory(
                activation_fd, "probe", create=True
            )
            state.callback(os.close, probe_fd)
            state_check()
            acceptance, probe_records = _accept(
                http_probe,
                runtime,
                auth,
                identity,
                probe_fd,
                root / "activation/probe",
            )
            verify_public_route(
                docker,
                compose["x-depositar-plan"].get("native_public"),
                ids[0],
            )
            state_check()
            _same(
                query.verify_authority(
                    context, observe_runtime=routed.observe
                ),
                auth.catalog,
            )
            _same(
                routed.last[1],
                routed_proof,
                "runtime_changed_during_acceptance",
            )
            routed.verify_gpu_ownership(config, gpu_runner)
            authority_check()
            routed.observe()
            _same(
                routed.last[1],
                routed_proof,
                "runtime_changed_during_acceptance",
            )
            runtime.verify_client()
            transport.close()
        _same(query.read_authority(context), auth.catalog)
        _same(credentials.read_api_key_authority(config, store), auth.key)
        state_check()
        result = _completion(identity, routed_proof, acceptance)
        publish("complete.json", result)
        _require(
            set(activation_records) | {"probe"} == ACTIVATION_FILES,
            "state_changed",
        )
        state_check()
        pointer = _pointer(identity, result)
        returned = {
            **result,
            "active_changed": True,
            "activation_performed": True,
        }
        store.write("active.json", pointer)
        return returned


def _verify_routes(routes_fd, candidate, active):
    """The candidate never changes; active.conf holds exactly ``active``."""
    _require(
        set(os.listdir(routes_fd))
        == gateway.ROUTES | ({"active.conf"} if active is not None else set()),
        "state_changed",
    )
    _require(
        private_io.read_file(
            routes_fd,
            "candidate.conf",
            mode=0o600,
            max_bytes=gateway.MAX_ROUTE_BYTES,
        )
        == candidate,
        "candidate_changed",
    )
    if active is not None:
        _require(
            private_io.read_file(
                routes_fd,
                "active.conf",
                mode=0o600,
                max_bytes=gateway.MAX_ROUTE_BYTES,
            )
            == active,
            "active_route_changed",
        )
