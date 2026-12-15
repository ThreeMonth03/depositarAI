"""
Prepare the singleton gateway for an authenticated completed private release.

This first gateway lifecycle step writes a candidate route and pinned plan
only. Beside a routed release it writes them as the standby binding
(``gateway-standby/``) and leaves the routed binding alone. It never starts
Nginx, publishes active.conf, reloads routing or changes active state.
Activation must freshly authenticate routed peers and probe the host's
loopback endpoint; these prepared records grant neither capability.
"""

from __future__ import annotations

from contextlib import ExitStack
import copy
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import time

from search.operations.config import ProductConfig
from search.operations.deployment import composition
from search.operations.deployment.images import authority as image_evidence
from search.operations.deployment.gateway import bindings
from search.operations.deployment.gateway import runtime as gateway_runtime
from search.operations.deployment import inference
from search.operations.deployment.images import build as image_build
from search.operations.deployment.release import (
    controller as release,
    runtime as release_runtime,
)
from search.operations.deployment import runtime_docker, source_bundle
from search.operations.shared import container_logging, private_io
from search.operations.shared import phase_timer
from search.operations.state import StateStore


FILES = {"intent.json", "compose.json", "prepared.json", "routes"}
ROUTES = {"candidate.conf"}
MAX_ROUTE_BYTES = 16 * 1024
TOTAL_SECONDS = runtime_docker.TOTAL_SECONDS + 600


# Closed codes the CLI may report; a test keeps this in step with every
# literal passed to _require/_same.
ERROR_CODES = frozenset(
    {"gateway_preparation_failed"}
    | {
        "gateway_" + code
        for code in (
            "client_changed",
            "completed_release_required",
            "evidence_changed",
            "existing_runtime_not_adopted",
            "image_changed",
            "partial_state_recovery_required",
            "preparation_deadline",
            "previous_binding",
            "product_state_invalid",
            "release_changed",
            "route_changed",
            "route_invalid",
            "standby_other_release",
            "state_changed",
            "switch_open",
        )
    }
)


class GatewayError(ValueError):
    """Closed gateway diagnostics without private responses or operator
    bytes.
    """


def _require(condition, code):
    if not condition:
        raise GatewayError("gateway_" + code)


def _require_candidate(store, completed, own_images, verify_runtime):
    """Prepare only the latest started release, or reread the previous
    release of the last switch: a newer release has started since, and its
    sealed preparation names its completion instead. Only switch-gateway
    rereads that binding; a full preparation would recheck the release as
    the latest started one."""
    if own_images:
        _require(not verify_runtime, "previous_binding")
    else:
        _same(store.read("release-candidate.json"), completed)


def _same(actual, expected, code="evidence_changed"):
    _require(
        private_io.canonical(actual) == private_io.canonical(expected), code
    )


def _guarded(config, store, run):
    try:
        _require(
            isinstance(config, ProductConfig)
            and isinstance(store, StateStore)
            and store.root == config.state_root
            and os.geteuid() != 0,
            "product_state_invalid",
        )
        return run()
    except GatewayError:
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
        raise GatewayError("gateway_preparation_failed") from None


def prepare_gateway(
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
):
    """
    Reverify existing CPU3 and stage candidates, with no deployment mutation.

    The caller holds the product lock. The completed release verifier owns the
    catalog lock and rechecks its source, images, model files, query authority,
    GPU ownership and leased runtime. The original model/HTTP acceptance stays
    bound to that exact running identity; preparation does not repeat it. A
    missing/partial release is rejected without starting or repairing services.
    """
    return _guarded(
        config,
        store,
        lambda: _prepare(
            config,
            store,
            revision,
            catalog_plan,
            Path(repo_root),
            source_runner,
            docker_runner,
            catalog_runner,
            gpu_runner,
        ),
    )


def read_prepared_gateway(
    config,
    store,
    revision,
    catalog_plan,
    *,
    repo_root,
    source_runner=None,
    operator_revision=None,
):
    """Recheck an existing preparation's records without the runtime.

    Activation verifies the same release, catalog, inference and models
    itself before it starts the gateway, so repeating the runtime half of
    preparation there only doubled the wait. This still requires the exact
    sealed candidate, release records and source revision; a missing or
    partial preparation is rejected.
    """
    return _guarded(
        config,
        store,
        lambda: _prepare(
            config,
            store,
            revision,
            catalog_plan,
            Path(repo_root),
            source_runner,
            None,
            None,
            None,
            verify_runtime=False,
            operator_revision=operator_revision,
        ),
    )


def _verify_runtime(
    config,
    store,
    revision,
    catalog_plan,
    repo,
    runners,
    *,
    deadline,
    proof,
    authority,
    source_plan,
    completed,
    standby,
):
    """Reverify the completed release and the absent gateway runtime.

    For a standby binding the routed gateway stays; the completed-release
    check proves it with the routed release.
    """
    source_runner, docker_runner, catalog_runner, gpu_runner = runners
    # Every client handle exits successfully before any candidate
    # publication.
    with ExitStack() as transport:
        client = Path(
            transport.enter_context(
                tempfile.TemporaryDirectory(prefix="depositar-gateway-client-")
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
            max_commands=16,
            verify_client=verify_client,
        )

        @phase_timer.timed("gateway_images")
        def verify_gateway_image():
            for reference in (
                proof["image_id"],
                image_build.TAGS[gateway_runtime.ROLE] + revision,
            ):
                _same(
                    source_bundle.validate_built_image(
                        source_plan,
                        gateway_runtime.ROLE,
                        proof["image_id"],
                        docker.inspect(reference),
                    ),
                    proof,
                    "image_changed",
                )

        def no_gateway_runtime():
            _require(
                not any(
                    runtime_docker.project_inventory(
                        docker, composition.GATEWAY_PROJECT
                    )
                ),
                "existing_runtime_not_adopted",
            )

        verify_gateway_image()
        if not standby:
            no_gateway_runtime()
        # Beside a routed release, this check also holds the routed release
        # and its gateway to their recorded proof.
        accepted = release.verify_completed_private_release(
            config,
            store,
            revision,
            catalog_plan,
            repo_root=repo,
            source_runner=source_runner,
            docker_runner=docker_runner,
            catalog_runner=catalog_runner,
            gpu_runner=gpu_runner,
        )
        _require(
            accepted.get("runtime_reused") is True,
            "completed_release_required",
        )
        _same(
            {
                key: value
                for key, value in accepted.items()
                if key != "runtime_reused"
            },
            completed,
        )
        verify_gateway_image()
        if not standby:
            no_gateway_runtime()
        _same(
            image_evidence.read_completed_images(config, store, source_plan),
            authority,
        )
        verify_client()


@phase_timer.timed("gateway_preparation")
def _prepare(
    config,
    store,
    revision,
    catalog_plan,
    repo,
    source_runner,
    docker_runner,
    catalog_runner,
    gpu_runner,
    *,
    verify_runtime=True,
    operator_revision=None,
):
    checkout_revision = operator_revision or revision
    inference._source_revision(repo, checkout_revision, source_runner)
    source_plan = source_bundle.committed_source_plan(
        repo,
        revision,
        runner=source_runner,
        operator_revision=checkout_revision,
    )
    plans = composition.render_composition(
        config,
        catalog_plan,
        composition.QueryBindingPaths.for_catalog(config, catalog_plan),
        revision,
        uid=os.geteuid(),
        gid=os.getegid(),
        inference_source_sha256=source_plan["services"]["reranker"][
            "source_sha256"
        ],
    )
    cpu_project = plans["release"]["name"]
    slot_name = cpu_project.removeprefix("depositar-ai-")
    pointer = release.release_peer.read_pointer(store)
    # Beside a routed release this preparation becomes the standby binding.
    standby = pointer is not None and pointer["release_project"] != cpu_project
    binding = bindings.STANDBY if standby else bindings.ROUTED
    root = config.state_root / binding
    names = set(os.listdir(store.fd))
    _require(bindings.JOURNAL not in names, "switch_open")
    _require(
        standby or bindings.STANDBY not in names,
        "partial_state_recovery_required",
    )
    if standby and binding in names:
        _require(
            bindings.standby_release(store)["release_project"] == cpu_project,
            "standby_other_release",
        )
    previous = (
        standby and binding in names and bindings.standby_is_previous(store)
    )
    own_images = previous or checkout_revision != revision
    with ExitStack() as stack:
        parent = private_io.open_child_directory(store.fd, "releases")
        stack.callback(os.close, parent)
        slot = private_io.open_child_directory(parent, slot_name)
        stack.callback(os.close, slot)
        _require(
            set(os.listdir(slot)) == release.FILES,
            "completed_release_required",
        )
        records = {
            name: image_build._record(slot, name) for name in release.FILES
        }
        completed = records["complete.json"]
        _require_candidate(store, completed, own_images, verify_runtime)
        _require(
            completed.get("status") == "private_release_running"
            and completed.get("revision") == revision
            and completed.get("project") == cpu_project,
            "completed_release_required",
        )
        reused = binding in names
        gateway_fd = routes_fd = None
        # A standby binding the gateway routed before keeps previous.json.
        files = FILES
        if reused:
            gateway_fd = private_io.open_child_directory(store.fd, binding)
            stack.callback(os.close, gateway_fd)
            if previous:
                files = FILES | {bindings.PREVIOUS}
            _require(
                set(os.listdir(gateway_fd)) == files,
                "partial_state_recovery_required",
            )
            routes_fd = private_io.open_child_directory(gateway_fd, "routes")
            stack.callback(os.close, routes_fd)
            _require(
                set(os.listdir(routes_fd)) == ROUTES,
                "partial_state_recovery_required",
            )
        deadline = time.monotonic() + TOTAL_SECONDS
        authority = image_evidence.read_completed_images(
            config, store, source_plan, own=own_images
        )
        proof = authority["images"][gateway_runtime.ROLE]
        _require(reused or verify_runtime, "partial_state_recovery_required")
        if verify_runtime:
            _verify_runtime(
                config,
                store,
                revision,
                catalog_plan,
                repo,
                (source_runner, docker_runner, catalog_runner, gpu_runner),
                deadline=deadline,
                proof=proof,
                authority=authority,
                source_plan=source_plan,
                completed=completed,
                standby=standby,
            )
        gateway = copy.deepcopy(plans["gateway"])
        service = gateway["services"][gateway_runtime.ROLE]
        service.update(
            image=proof["image_id"],
            labels=release_runtime._labels(
                records["lease.json"],
                gateway_runtime.ROLE,
                proof["source_sha256"],
            ),
        )
        gateway_runtime._plan(
            gateway, records["compose.json"], records["lease.json"], proof
        )
        if reused:
            container_logging.preserve_legacy_logging(
                gateway, image_build._record(gateway_fd, "compose.json")
            )
        route = gateway["x-depositar-plan"]["route_text"].encode("utf-8")
        _require(0 < len(route) <= MAX_ROUTE_BYTES, "route_invalid")
        identity = {
            "schema_version": 1,
            "revision": revision,
            "project": composition.GATEWAY_PROJECT,
            "release_project": cpu_project,
            "release_complete_sha256": release.execution.digest_record(
                completed
            ),
            "release_lease_sha256": release.execution.digest_record(
                records["lease.json"]
            ),
            "source_manifest_sha256": authority["source_manifest_sha256"],
            "gateway_image_proof": proof,
            "compose_sha256": release.execution.digest_record(gateway),
            "route_sha256": hashlib.sha256(route).hexdigest(),
            "active_changed": False,
        }
        result = {
            **identity,
            "status": "gateway_prepared",
            "activation_required": True,
            "confers_runtime_authority": False,
            "runtime_verified": False,
            "gateway_verified": False,
            "ports_published": False,
            "active_route_published": False,
            "activation_performed": False,
            "loopback_verified": False,
            "routed_two_turn_search_verified": False,
            "routed_session_reset_verified": False,
        }

        def check_release():
            inference._source_revision(repo, checkout_revision, source_runner)
            store._check_directory()
            private_io.verify_directory(parent, config.state_root / "releases")
            private_io.verify_directory(
                slot, config.state_root / "releases" / slot_name
            )
            _require(set(os.listdir(slot)) == release.FILES, "release_changed")
            for name, value in records.items():
                _same(image_build._record(slot, name), value)
            _require_candidate(store, completed, own_images, verify_runtime)
            _require(time.monotonic() < deadline, "preparation_deadline")

        check_release()

        def check_candidate(expected_files):
            private_io.verify_directory(gateway_fd, root)
            private_io.verify_directory(routes_fd, root / "routes")
            _require(
                set(os.listdir(gateway_fd)) == expected_files
                and set(os.listdir(routes_fd)) == ROUTES,
                "state_changed",
            )
            _same(image_build._record(gateway_fd, "intent.json"), identity)
            _same(image_build._record(gateway_fd, "compose.json"), gateway)
            _require(
                private_io.read_file(
                    routes_fd,
                    "candidate.conf",
                    mode=0o600,
                    max_bytes=MAX_ROUTE_BYTES,
                )
                == route,
                "route_changed",
            )

        if reused:
            check_candidate(files)
            _same(image_build._record(gateway_fd, "prepared.json"), result)
        else:
            gateway_fd = private_io.open_child_directory(
                store.fd, binding, create=True
            )
            stack.callback(os.close, gateway_fd)
            private_io.write_json(
                gateway_fd,
                "intent.json",
                identity,
                max_bytes=image_build.MAX_RECORD_BYTES,
            )
            routes_fd = private_io.open_child_directory(
                gateway_fd, "routes", create=True
            )
            stack.callback(os.close, routes_fd)
            private_io.write_file(
                routes_fd, "candidate.conf", route, max_bytes=MAX_ROUTE_BYTES
            )
            private_io.write_json(
                gateway_fd,
                "compose.json",
                gateway,
                max_bytes=image_build.MAX_RECORD_BYTES,
            )
            check_release()
            check_candidate(FILES - {"prepared.json"})
            _require(time.monotonic() < deadline, "preparation_deadline")
            private_io.write_json(
                gateway_fd,
                "prepared.json",
                result,
                max_bytes=image_build.MAX_RECORD_BYTES,
            )
        private_io.verify_directory(gateway_fd, root)
        private_io.verify_directory(routes_fd, root / "routes")
        check_release()
        _same(image_build._record(gateway_fd, "prepared.json"), result)
        check_candidate(files)
        _require(time.monotonic() < deadline, "preparation_deadline")
        return {**result, "preparation_reused": reused, "binding": binding}
