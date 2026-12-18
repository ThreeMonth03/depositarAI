"""Small Compose release workflow for one frontend/BFF image pair.

Updates briefly close admission, preserve Redis and private inference/catalog,
and retain the last release for explicit operator rollback. Compose owns
runtime reconciliation; no automatic recovery controller or container adoption
exists.
"""

import copy
import hashlib
import http.client
import json
import os
import re
import stat
import subprocess
import sys
import uuid
from contextlib import closing, contextmanager
from io import BytesIO
from pathlib import Path
from socket import timeout as SocketTimeout
from types import SimpleNamespace
from urllib.parse import urlsplit

from search.operations.deployment import tls
from search.operations.deployment.frontend import health
from search.operations.deployment.public_entry import (
    diagnostics,
    host,
    modes,
    preflight,
    redis_disk,
)
from search.operations.deployment.public_entry import profile as public_entry
from search.operations.deployment.public_entry.antibot import INGRESS
from search.operations.shared import persistent_usage, private_io
from search.operations.shared.container_logging import logging_config
from search.serialization import strict_json
from search.transport.version import CONVERSATION_CONTRACT_VERSION
from search.web.site_notice import MOUNT as NOTICE_MOUNT

EDGE_SERVICES = frozenset({"public-entry", "quota-redis"})
SERVICES = EDGE_SERVICES | {"public-web", "public-frontend"}
ANTIBOT_SERVICES = frozenset({"public-edge", "antibot"})
POLICY_ASSETS = ("antibot-policy.yaml",)
ROUTE_ASSETS = (
    "apisix.yaml",
    "config.yaml",
    "antibot-nginx.conf",
    "depositar-abuse.lua",
    *POLICY_ASSETS,
)

# Run the target checkout's renderer even when the deploy CLI is from a
# different checkout (for example, during rollback with --target-source).
_RENDER_ROUTE_HASHES = """\
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path.cwd()))
from search.operations.deployment.public_entry.profile import (
    load_public_entry_config, render_public_entry,
)

config = load_public_entry_config(Path(sys.argv[1]))
assets = render_public_entry(config)["assets"]
print(json.dumps({
    name: hashlib.sha256(assets[name].encode("utf-8")).hexdigest()
    for name in sys.argv[2:] if name in assets
}))
"""


def _native(profile):
    return "native_gateway" in profile.get("x-depositar-plan", {})


def _entry_services(snapshot):
    return (
        ["public-edge", "public-entry"]
        if "public-edge" in snapshot["compose"]["services"]
        else ["public-entry"]
    )


ERROR_CODES = frozenset(
    "public_entry_" + code
    for code in (
        "operation_locked",
        "lock_unsafe",
        "not_started",
        "snapshot_invalid",
        "snapshot_capacity",
        "preparation_changed",
        "material_changed",
        "profile_changed",
        "profile_stale",
        "profile_render_failed",
        "no_previous_version",
        "pending_operation",
        "runtime_changed",
        "logging_policy_changed",
        "mode_unsealed",
        "redis_disk_capacity",
        "challenge_disk_capacity",
        "storage_unavailable",
    )
)


class PublicEntryUpdateError(ValueError):
    """Closed diagnostics; Compose output and secrets never enter API
    reports.
    """


def _require(condition, code):
    if not condition:
        raise PublicEntryUpdateError("public_entry_" + code)


def _json(path):
    return strict_json(host._read(path))


def _write(root, name, value):
    descriptor = private_io.open_directory(root)
    try:
        private_io.write_json(
            descriptor, name, value, replace=True, max_bytes=2 * 1024**2
        )
    finally:
        os.close(descriptor)


def _remove(root, name):
    descriptor = private_io.open_directory(root)
    try:
        os.unlink(name, dir_fd=descriptor)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


@contextmanager
def _lock(state_root):
    parent = private_io.open_directory(state_root)
    descriptor = None
    try:
        descriptor = os.open(
            ".public-entry-operation.lock",
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
            0o600,
            dir_fd=parent,
        )
        info = os.fstat(descriptor)
        _require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.geteuid()
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o600,
            "lock_unsafe",
        )
        import fcntl

        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise PublicEntryUpdateError(
                "public_entry_operation_locked"
            ) from None
        yield state_root / "public-entry"
    finally:
        if descriptor is not None:
            os.close(descriptor)
        os.close(parent)


def _run(runner, command, *, timeout=30):
    return runner(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=True,
    )


def _compose(snapshot, runner, *arguments, timeout=90):
    return _run(
        runner,
        ["docker", "compose", "-f", snapshot["compose_file"], *arguments],
        timeout=timeout,
    )


def _base(root):
    report = _json(root / "prepared.json")
    files = report.get("files", {})
    _require(
        type(files) is dict
        and "compose.json" in files
        and set(files)
        <= {
            "compose.json",
            "config.yaml",
            "apisix.yaml",
            "redis.conf",
            "apisix-start.sh",
            "redis-start.sh",
            "depositar_identity.lua",
            "depositar-quota-response.lua",
            "depositar-quota-refund.lua",
            "depositar-abuse.lua",
            "antibot-nginx.conf",
            "antibot-errors.conf",
            "antibot-request.js",
            "antibot-policy.yaml",
            "abuse.js",
        },
        "preparation_changed",
    )
    for name, digest in files.items():
        _require(
            hashlib.sha256(host._read(root / name)).hexdigest() == digest,
            "preparation_changed",
        )
    profile = _json(root / "compose.json")
    expected = EDGE_SERVICES if _native(profile) else SERVICES
    if profile.get("x-depositar-plan", {}).get("antibot_enabled") is True:
        expected |= ANTIBOT_SERVICES
    _require(set(profile.get("services", {})) == expected, "profile_changed")
    return profile, files


def _material(config, profile):
    values = {"config": config.to_dict(), "files": {}}
    paths = [config.edge_secret_file, config.redis_password_file]
    if config.native_gateway_tls is not None:
        paths.extend(
            config.native_gateway_tls / name
            for name in tls.generation_files(*tls.NATIVE_PEERS)
        )
    for path in (
        config.guest_session_secret_file,
        config.antibot_signing_key_file,
    ):
        if path is not None:
            paths.append(path)
    web = profile["services"].get("public-web", {})
    # The sealed Compose profile binds the directory. Notice contents change
    # independently of an entry generation.
    paths.extend(
        Path(mount["source"])
        for mount in web.get("volumes", ())
        if mount["target"] != str(NOTICE_MOUNT)
    )
    for path in paths:
        raw = public_entry._read_private(
            path, uid=os.geteuid(), maximum=256 * 1024
        )
        values["files"][str(path)] = hashlib.sha256(raw).hexdigest()
    return hashlib.sha256(private_io.canonical(values)).hexdigest()


def _snapshot(root, profile, files, material):
    value = {
        "schema_version": 1,
        "compose": profile,
        "web_image": profile["services"].get("public-web", {}).get("image"),
        "web_nginx_image": profile["services"]
        .get("public-frontend", {})
        .get("image"),
        "revision": profile["x-depositar-plan"].get("revision"),
        "asset_sha256": files,
        "material_sha256": material,
    }
    generation = hashlib.sha256(private_io.canonical(value)).hexdigest()
    value.update(
        generation=generation,
        compose_file=str(root / "versions" / generation / "compose.json"),
    )
    return value


def _save_snapshot(root, snapshot):
    versions = private_io.open_directory(root / "versions", create=True)
    try:
        generation = snapshot["generation"]
        if os.path.lexists(root / "versions" / generation):
            existing = _read_snapshot(root, generation)
            _require(existing == snapshot, "snapshot_invalid")
            return
        compose = private_io.canonical(snapshot["compose"])
        record = private_io.canonical(snapshot)
        used = persistent_usage.directory_bytes(versions, allocated=True)
        reserve = persistent_usage.publication_bytes(
            versions, len(compose), len(record)
        )
        _require(
            used + reserve <= persistent_usage.ENTRY_HISTORY_BYTES,
            "snapshot_capacity",
        )
        temporary = ".staging-" + uuid.uuid4().hex
        directory = private_io.open_child_directory(
            versions, temporary, create=True
        )
        try:
            private_io.write_file(
                directory,
                "compose.json",
                compose,
                max_bytes=2 * 1024**2,
            )
            private_io.write_file(
                directory, "snapshot.json", record, max_bytes=2 * 1024**2
            )
        finally:
            os.close(directory)
        private_io.verify_directory(versions, root / "versions")
        _require(
            not os.path.lexists(root / "versions" / generation),
            "snapshot_invalid",
        )
        os.rename(
            temporary, generation, src_dir_fd=versions, dst_dir_fd=versions
        )
        os.fsync(versions)
    finally:
        os.close(versions)


def _read_snapshot(root, generation):
    _require(
        type(generation) is str and re.fullmatch(r"[0-9a-f]{64}", generation),
        "snapshot_invalid",
    )
    directory = root / "versions" / generation
    value = _json(directory / "snapshot.json")
    fields = {
        key: value[key]
        for key in (
            "schema_version",
            "compose",
            "web_image",
            "web_nginx_image",
            "revision",
            "asset_sha256",
            "material_sha256",
        )
    }
    _require(
        hashlib.sha256(private_io.canonical(fields)).hexdigest() == generation
        and value["generation"] == generation
        and value["compose_file"] == str(directory / "compose.json")
        and _json(directory / "compose.json") == value["compose"],
        "snapshot_invalid",
    )
    return value


def _same_profile_except_images(profile, base):
    if _native(base) or _native(profile):
        return profile == base
    comparison = copy.deepcopy(profile)
    for role in ("public-web", "public-frontend"):
        comparison["services"][role]["image"] = base["services"][role]["image"]
    comparison["x-depositar-plan"]["revision"] = base["x-depositar-plan"][
        "revision"
    ]
    return comparison == base


def _verify_seal(config, root, snapshot):
    base, files = _base(root)
    _require(snapshot["asset_sha256"] == files, "preparation_changed")
    _require(
        snapshot["material_sha256"] == _material(config, base),
        "material_changed",
    )
    profile = snapshot["compose"]
    _require(_same_profile_except_images(profile, base), "profile_changed")


def _verify(config, root, snapshot, inspector):
    _verify_seal(config, root, snapshot)
    profile = snapshot["compose"]
    if "quota_modes" in profile["x-depositar-plan"]:
        modes.current_mode(config.state_root)
    _verify_publishing_bridge(config, profile)
    if _native(profile):
        _require(
            config.native_gateway_subnet is not None
            and all(
                snapshot[field] is None
                for field in ("web_image", "web_nginx_image", "revision")
            ),
            "profile_changed",
        )
        return
    _verify_website_images(profile, snapshot, inspector)


def _verify_publishing_bridge(config, profile):
    edge = profile["services"].get("public-edge", {})
    if not edge.get("ports"):
        return None
    try:
        network = profile["networks"][INGRESS]
        attached = INGRESS in edge["networks"]
    except (KeyError, TypeError):
        raise PublicEntryUpdateError("public_entry_profile_changed") from None
    reserved_subnet = str(config.publishing_subnet())
    _require(
        attached
        and network
        == {
            "driver": "bridge",
            "internal": False,
            "ipam": {"config": [{"subnet": reserved_subnet}]},
        },
        "profile_changed",
    )
    return network["ipam"]["config"][0]["subnet"]


def _verify_website_images(profile, snapshot, inspector):
    for field, role, capability in (
        ("web_image", "public-web", host.CAPABILITY),
        ("web_nginx_image", "public-frontend", host.FRONTEND_CAPABILITY),
    ):
        image = snapshot[field]
        proof = inspector(image)
        labels = proof.get("Labels") if type(proof) is dict else None
        _require(
            type(image) is str
            and host.IMAGE.fullmatch(image)
            and type(proof) is dict
            and proof.get("Id") == image
            and type(labels) is dict
            and profile["services"][role]["image"] == image
            and labels.get(capability)
            == (
                host.CAPABILITY_VERSION
                if capability == host.CAPABILITY
                else "1"
            )
            and labels.get(host.CAPABILITY) == host.CAPABILITY_VERSION
            and labels.get("org.opencontainers.image.revision")
            == snapshot["revision"],
            "profile_changed",
        )
        if role == "public-web":
            _require(
                labels.get(host.CONVERSATION_CAPABILITY)
                == str(CONVERSATION_CONTRACT_VERSION),
                "profile_changed",
            )
    _require(
        profile["x-depositar-plan"]["revision"] == snapshot["revision"],
        "profile_changed",
    )


def _report(status, state, *, changed=False):
    return {
        "schema_version": 1,
        "status": status,
        "generation": state["generation"],
        "previous_generation": state.get("previous_generation"),
        "web_image": state["web_image"],
        "web_nginx_image": state["web_nginx_image"],
        "revision": state["revision"],
        "compose_file": state["compose_file"],
        "deployment_performed": changed,
        "public_entry_changed": changed,
        "active_changed": False,
        "public_readiness_verified": False,
    }


def _stop(snapshot, runner):
    _compose(
        snapshot,
        runner,
        "stop",
        "--timeout",
        "10",
        *_entry_services(snapshot),
        timeout=30,
    )


DOCUMENT_LIMIT = health.DOCUMENT_LIMIT
ASSET_TYPES = health.ASSET_MIME_TYPES


def _http_check(connection, authority, path, probe):
    status = None
    try:
        connection.request("GET", path, headers={"Host": authority})
        with closing(connection.getresponse()) as response:
            status = response.status
            return _read_probe(response, probe)
    except (OSError, http.client.HTTPException) as error:
        if isinstance(error, ConnectionRefusedError):
            check = "connection_refused"
        elif isinstance(error, (TimeoutError, SocketTimeout)):
            check = "timeout"
        else:
            check = "http_transport"
        raise diagnostics.ReadinessError(probe, check, status) from None
    finally:
        connection.close()


def _internal_check(target, runner, authority, path, probe):
    # Use APISIX's own loopback from inside the sealed container. The public
    # listener has no header, query parameter or path that bypasses the mode.
    body_limit = health.ASSET_LIMIT if probe in ASSET_TYPES else DOCUMENT_LIMIT
    wire_limit = body_limit + 65536 + 1
    try:
        result = _compose(
            target,
            runner,
            "exec",
            "--no-TTY",
            "public-entry",
            "/bin/bash",
            "-ec",
            "exec 3<>/dev/tcp/127.0.0.1/9080; "
            """printf 'GET %s HTTP/1.0\r\nHost: %s\r\n\r\n' "$1" "$2" >&3; """
            'head -c "$3" <&3',
            "--",
            path,
            authority,
            str(wire_limit),
            timeout=5,
        )
        wire = SimpleNamespace(makefile=lambda _: BytesIO(result.stdout))
        with closing(http.client.HTTPResponse(wire)) as response:
            response.begin()
            # The capture may end before the upstream response does.
            if len(result.stdout) >= wire_limit:
                raise diagnostics.ReadinessError(
                    probe, "body_limit", response.status
                )
            return _read_probe(response, probe)
    except subprocess.TimeoutExpired:
        raise diagnostics.ReadinessError(probe, "timeout") from None
    except (subprocess.CalledProcessError, OSError, http.client.HTTPException):
        raise diagnostics.ReadinessError(probe, "http_transport") from None


def _read_probe(response, probe):
    status = response.status
    if probe in ASSET_TYPES:
        error = health.asset_error(response, probe)
        if error:
            raise diagnostics.ReadinessError(probe, error, status)
        return b""
    expected = 503 if probe in {"maintenance_home", "maintenance_api"} else 200
    if status != expected:
        raise diagnostics.ReadinessError(probe, "http_status", status)
    body = response.read(DOCUMENT_LIMIT + 1)
    if len(body) > DOCUMENT_LIMIT:
        raise diagnostics.ReadinessError(probe, "body_limit", status)
    return body


def _verify_health(body):
    if not health.health_ok(body):
        raise diagnostics.ReadinessError("health", "health_json", 200)


def _homepage_assets(body):
    try:
        return health.homepage_assets(body)
    except ValueError as error:
        raise diagnostics.ReadinessError("homepage", str(error), 200) from None


def _smoke(config, target=None, runner=subprocess.run):
    """Probe the public listener and the website behind maintenance."""
    connection = http.client.HTTPConnection(
        "127.0.0.1", config.loopback_port, timeout=5
    )
    authority = urlsplit(config.public_origin).netloc
    _verify_health(_http_check(connection, authority, "/healthz", "health"))
    if getattr(config, "tightened_quotas", None) and (
        modes.current_mode(config.state_root) == "maintenance"
    ):
        _verify_maintenance(connection, authority)
        _verify_website(
            lambda path, probe: _internal_check(
                target, runner, authority, path, probe
            )
        )
    else:
        _verify_website(
            lambda path, probe: _http_check(connection, authority, path, probe)
        )


def _verify_website(check):
    body = check("/", "homepage")
    for path in _homepage_assets(body):
        check(path, path.rsplit(".", 1)[1])


def _run_smoke(config, target, runner, override):
    if override is None:
        _smoke(config, target, runner)
    else:
        override(config)


def _verify_maintenance(connection, authority):
    home = _http_check(connection, authority, "/", "maintenance_home")
    if modes.MAINTENANCE_MARKER not in home:
        raise diagnostics.ReadinessError(
            "maintenance_home", "root_missing", 503
        )
    body = _http_check(connection, authority, "/api/access", "maintenance_api")
    expected = {"error": {"code": modes.MAINTENANCE_CODE}}
    if body.strip() != private_io.canonical(expected).strip():
        raise diagnostics.ReadinessError("maintenance_api", "health_json", 503)


def _candidate(
    config,
    release_compose,
    web_image,
    web_nginx_image,
    inspector,
    prepared,
):
    return host.configured_entry(
        config,
        release_compose,
        web_image,
        web_nginx_image,
        inspector,
        sealed_ingress=_verify_publishing_bridge(config, prepared),
    )["compose"]


def _active(root):
    _require((root / "active.json").exists(), "not_started")
    state = _json(root / "active.json")
    snapshot = _read_snapshot(root, state.get("generation"))
    _require(
        state.get("web_image") == snapshot["web_image"]
        and state.get("web_nginx_image") == snapshot["web_nginx_image"]
        and state.get("revision") == snapshot["revision"],
        "snapshot_invalid",
    )
    return state, snapshot


def _target_route_hashes(config_file, repo_root, assets):
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-c",
                _RENDER_ROUTE_HASHES,
                str(config_file),
                *assets,
            ],
            cwd=repo_root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=30,
        )
        return strict_json(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise PublicEntryUpdateError(
            "public_entry_profile_render_failed"
        ) from None


def _verify_route_hashes(config_file, repo_root, files, assets):
    sealed = {name: files[name] for name in assets if name in files}
    _require(
        _target_route_hashes(config_file, repo_root, assets) == sealed,
        "profile_stale",
    )


def verify_route_profile(entry, repo_root):
    """Compare the target render with the active or freshly prepared seal."""
    if not os.path.lexists(entry.state_root / "public-entry"):
        # Initial gateway setup precedes the first public-entry preparation.
        return
    with _lock(entry.state_root) as root:
        _require(
            not os.path.lexists(root / "pending.json"), "pending_operation"
        )
        _, files = _base(root)
        if os.path.lexists(root / "active.json"):
            _, active = _active(root)
            _require(files == active["asset_sha256"], "preparation_changed")
        _verify_route_hashes(entry.config_file, repo_root, files, ROUTE_ASSETS)


def public_entry_mode(config_path, selection):
    """Change admission policy without reloading or replacing any service."""
    config = public_entry.load_public_entry_config(Path(config_path))
    with _lock(config.state_root) as root:
        _require(not (root / "pending.json").exists(), "pending_operation")
        _, snapshot = _active(root)
        _verify_seal(config, root, snapshot)
        plan = snapshot["compose"]["x-depositar-plan"]
        _require(
            config.tightened_quotas and "quota_modes" in plan, "mode_unsealed"
        )
        record, changed = modes.select(config.state_root, selection)
        return {"status": "public_entry_mode", "changed": changed, **record}


def check_public_entry_storage(config_path):
    """Check retained storage before stopping an existing public entrance."""
    config = public_entry.load_public_entry_config(Path(config_path))
    with _lock(config.state_root) as root:
        try:
            mode = modes.upgrade_status(config.state_root)
            data = root / "redis-data"
            os.close(private_io.open_directory(data))
            _require(
                redis_disk.fits_startup_budget(data), "redis_disk_capacity"
            )
        except (OSError, subprocess.SubprocessError):
            raise PublicEntryUpdateError(
                "public_entry_storage_unavailable"
            ) from None
        if config.antibot_enabled:
            _check_challenge_storage(root)
    return {"status": "public_entry_storage_ready", **mode}


def _check_challenge_storage(root):
    try:
        used = persistent_usage.challenge_bytes(root / "antibot-data")
    except (OSError, ValueError):
        raise PublicEntryUpdateError(
            "public_entry_storage_unavailable"
        ) from None
    _require(
        persistent_usage.challenge_next_allocation(used)
        <= persistent_usage.CHALLENGE_BYTES,
        "challenge_disk_capacity",
    )


def _start(
    target, runner, attempt, stage, services, *, pull="never", preserve=False
):
    attempt.enter(stage, services)
    attempt.attempted.update(services)
    _compose(
        target,
        runner,
        "up",
        "--detach",
        *(("--no-recreate",) if preserve else ()),
        "--no-deps",
        "--no-build",
        "--pull",
        pull,
        "--wait",
        "--wait-timeout",
        "90",
        *services,
        timeout=180,
    )


def _start_services(target, runner, attempt, bootstrap):
    pull = "missing" if bootstrap else "never"
    _stop(target, runner)
    if bootstrap:
        _start(
            target,
            runner,
            attempt,
            "start_redis",
            ("quota-redis",),
            pull=pull,
            preserve=True,
        )
    if not _native(target["compose"]):
        website = ("public-web", "public-frontend")
        _start(target, runner, attempt, "start_website", website)
        attempt.enter("verify_website_backend", website)
        preflight.verify_bound_backend(target["compose"], runner=runner)
    if "public-edge" in target["compose"]["services"]:
        _start(
            target,
            runner,
            attempt,
            "start_edge",
            ("antibot", "public-edge"),
            pull=pull,
        )
    _start(
        target, runner, attempt, "start_gateway", ("public-entry",), pull=pull
    )


def _verify_runtime_logging(target, runner):
    try:
        rows = diagnostics.service_rows(target, runner)
    except (ValueError, KeyError, TypeError):
        raise PublicEntryUpdateError(
            "public_entry_logging_policy_changed"
        ) from None
    configs = target["compose"]["services"]
    _require(rows.keys() == configs.keys(), "logging_policy_changed")
    for role, config in configs.items():
        logging = config["logging"]
        _require(
            rows[role].get("logging")
            == {
                "Type": logging["driver"],
                "Config": logging.get("options", {}),
            },
            "logging_policy_changed",
        )


def _publish(root, target, old, attempt):
    state = {
        key: target[key]
        for key in (
            "schema_version",
            "generation",
            "web_image",
            "web_nginx_image",
            "revision",
            "compose_file",
        )
    }
    state["previous_generation"] = None if old is None else old["generation"]
    attempt.enter("write_active")
    _write(root, "active.json", state)
    attempt.enter("remove_pending")
    _remove(root, "pending.json")
    return state


def _failure_reason(attempt, error, services):
    if attempt.stage.startswith("start_"):
        if isinstance(error, subprocess.TimeoutExpired):
            return "public_entry_compose_timeout"
        if any(
            services[role].get("health") == "unhealthy"
            for role in attempt.services
        ):
            return "public_entry_service_unhealthy"
        return "public_entry_service_start_failed"
    return {
        "stop_entrance": "public_entry_entrance_stop_failed",
        "verify_website_backend": "public_entry_backend_recheck_failed",
        "readiness": "public_entry_readiness_failed",
        "verify_logging": "public_entry_logging_policy_changed",
        "verify_snapshot": "public_entry_integrity_recheck_failed",
        "write_active": "public_entry_active_write_failed",
        "remove_pending": "public_entry_pending_remove_failed",
    }[attempt.stage]


def _failure_detail(attempt, error):
    if isinstance(error, diagnostics.ReadinessError):
        return error.details()
    if isinstance(
        error, (PublicEntryUpdateError, preflight.PublicEntryPreflightError)
    ):
        if (
            error.args
            and type(error.args[0]) is str
            and error.args[0] in ERROR_CODES | preflight.ERROR_CODES
        ):
            return {"check": error.args[0]}
    return diagnostics.command_failure(error)


def _pointer(root, name, key, generation):
    try:
        return (
            "candidate" if _json(root / name)[key] == generation else "other"
        )
    except FileNotFoundError:
        return "absent"
    except (OSError, ValueError, KeyError, TypeError):
        return "unknown"


def _record_failure(root, report):
    try:
        _write(root, "last-failure.json", report)
    except (OSError, ValueError):
        return False
    return True


def _report_failed_receipt_write(report):
    diagnostic = {
        key: report[key]
        for key in (
            "status",
            "failed_stage",
            "reason_code",
            "failure",
            "affected_services",
            "services_before_cleanup",
            "receipt_writes",
        )
    }
    try:
        print(json.dumps(diagnostic), file=sys.stderr, flush=True)
    except (OSError, ValueError):
        # A closed diagnostic stream must not prevent the entrance stopping.
        pass


def _record_before_cleanup(root, report):
    report["receipt_writes"] = {
        "before_cleanup": "succeeded",
        "after_cleanup": "pending",
    }
    report["failure_receipt"] = "before_cleanup"
    if not _record_failure(root, report):
        report["receipt_writes"]["before_cleanup"] = "failed"
        report["failure_receipt"] = "unavailable"
        _report_failed_receipt_write(report)


def _record_after_cleanup(root, report):
    previous = report["failure_receipt"]
    report["receipt_writes"]["after_cleanup"] = "succeeded"
    report["failure_receipt"] = (
        "complete" if previous == "before_cleanup" else "after_cleanup"
    )
    if not _record_failure(root, report):
        report["receipt_writes"]["after_cleanup"] = "failed"
        report["failure_receipt"] = previous


def _cleanup(target, runner, removable):
    cleanup = {"stop_entrance": "succeeded", "remove": "not_needed"}
    try:
        _stop(target, runner)
    except Exception as error:
        cleanup.update(
            stop_entrance="failed",
            stop_failure=diagnostics.command_failure(error),
        )
    if removable:
        try:
            _compose(
                target,
                runner,
                "rm",
                "--stop",
                "--force",
                *sorted(removable),
                timeout=90,
            )
            cleanup["remove"] = "succeeded"
        except Exception as error:
            cleanup.update(
                remove="failed",
                remove_failure=diagnostics.command_failure(error),
            )
    final = diagnostics.capture(target, runner)
    states = {role: row["state"] for role, row in final.items()}
    cleanup["services"] = states
    cleanup["still_running"] = sorted(
        role
        for role, state in states.items()
        if state in {"running", "restarting", "paused"}
    )
    if cleanup["stop_entrance"] == "failed" or cleanup["remove"] == "failed":
        cleanup["status"] = "failed"
    elif "unknown" in states.values():
        cleanup["status"] = "unverified"
    elif any(states[role] != "absent" for role in removable):
        cleanup["status"] = "failed"
    elif set(_entry_services(target)).intersection(cleanup["still_running"]):
        cleanup["status"] = "failed"
    else:
        cleanup["status"] = "complete"
    return cleanup


def _deployment_failure(root, target, old, runner, attempt, error, bootstrap):
    generation = target["generation"]
    compose = target["compose"]
    timing = attempt.timing()
    services = diagnostics.capture(target, runner, include_logs=True)
    report = {
        **_report("deployment_failed", target, changed=True),
        **timing,
        "failed_stage": attempt.stage,
        "reason_code": _failure_reason(attempt, error, services),
        "failure": _failure_detail(attempt, error),
        "candidate_generation": generation,
        "previous_generation": None if old is None else old["generation"],
        "baseline_revision": None if old is None else old["revision"],
        "compose_project": compose["name"],
        "affected_services": list(attempt.services),
        "services_before_cleanup": services,
        "active_record": _pointer(
            root, "active.json", "generation", generation
        ),
        "pending_record": _pointer(
            root, "pending.json", "candidate", generation
        ),
        "manual_rollback_required": old is not None,
        "cleanup": {"status": "pending"},
    }
    _record_before_cleanup(root, report)
    removable = compose["services"] if bootstrap else attempt.attempted
    report["cleanup"] = _cleanup(target, runner, removable)
    report["entrance_stop_requested"] = (
        report["cleanup"]["stop_entrance"] == "succeeded"
    )
    _record_after_cleanup(root, report)
    return report


def _deploy(
    config,
    root,
    target,
    old,
    runner,
    inspector,
    smoke,
    *,
    bootstrap=False,
    rollback=False,
):
    """Replace the entrance during a short maintenance window."""
    _verify(config, root, target, inspector)
    if not rollback:
        _require(
            all(
                service.get("logging") == logging_config()
                for service in target["compose"]["services"].values()
            ),
            "logging_policy_changed",
        )
    preflight.verify_bound_backend(target["compose"], runner=runner)
    preflight.verify_ingress_subnet(target["compose"], runner=runner)
    _save_snapshot(root, target)
    # This intent selects the rollback target after interruption.
    _write(
        root,
        "pending.json",
        {
            "schema_version": 1,
            "candidate": target["generation"],
            "previous": None if old is None else old["generation"],
        },
    )
    attempt = diagnostics.Attempt(
        "stop_entrance", tuple(_entry_services(target))
    )
    try:
        _start_services(target, runner, attempt, bootstrap)
        attempt.enter("verify_logging", sorted(target["compose"]["services"]))
        _verify_runtime_logging(target, runner)
        attempt.enter("readiness", _entry_services(target)[:1])
        _run_smoke(config, target, runner, smoke)
        attempt.enter("verify_snapshot", sorted(target["compose"]["services"]))
        _verify(config, root, target, inspector)
        state = _publish(root, target, old, attempt)
    except BaseException as error:
        report = _deployment_failure(
            root, target, old, runner, attempt, error, bootstrap
        )
        if not isinstance(error, Exception):
            raise
        return report
    return _report(
        "public_entry_started" if bootstrap else "public_entry_updated",
        state,
        changed=True,
    )


def bootstrap_public_entry(
    config_path,
    release_compose,
    web_image,
    web_nginx_image,
    *,
    runner=subprocess.run,
    image_inspector=host.inspect_web_image,
    smoke_probe=None,
    reuse_stopped_state=False,
):
    config = public_entry.load_public_entry_config(Path(config_path))
    with _lock(config.state_root) as root:
        prepared = (
            _base(root) if os.path.lexists(root / "prepared.json") else None
        )
        if prepared is not None:
            _verify_route_hashes(
                config_path, public_entry.ROOT, prepared[1], POLICY_ASSETS
            )
        if config.native_gateway_subnet is not None:
            preflight.refuse_legacy_entry(runner)
        if (root / "pending.json").exists():
            pending = _json(root / "pending.json")
            _require(
                set(pending) == {"schema_version", "candidate", "previous"}
                and pending["schema_version"] == 1
                and pending["previous"] is None,
                "pending_operation",
            )
            if (root / "active.json").exists():
                state, current = _active(root)
                _require(
                    current["generation"] == pending["candidate"]
                    and state.get("previous_generation") is None,
                    "pending_operation",
                )
            target = _read_snapshot(root, pending["candidate"])
            requested = _candidate(
                config,
                release_compose,
                web_image,
                web_nginx_image,
                image_inspector,
                target["compose"],
            )
            _require(requested == target["compose"], "profile_changed")
            return _deploy(
                config,
                root,
                target,
                None,
                runner,
                image_inspector,
                smoke_probe,
                bootstrap=True,
            )
        if (root / "active.json").exists():
            state, current = _active(root)
            requested = _candidate(
                config,
                release_compose,
                web_image,
                web_nginx_image,
                image_inspector,
                current["compose"],
            )
            _require(requested == current["compose"], "profile_changed")
            _verify(config, root, current, image_inspector)
            if state.get("previous_generation") is None:
                # Explicit up also handles first-boot cleanup failing after the
                # pending unlink. Compose preserves the existing Redis rather
                # than depending on an IO failure marker being durable.
                return _deploy(
                    config,
                    root,
                    current,
                    None,
                    runner,
                    image_inspector,
                    smoke_probe,
                    bootstrap=True,
                )
            preflight.verify_bound_backend(
                current["compose"],
                runner=runner,
            )
            _verify_runtime_logging(current, runner)
            _run_smoke(config, current, runner, smoke_probe)
            return _report("public_entry_unchanged", state)
        sealed_ingress = (
            _verify_publishing_bridge(config, prepared[0])
            if prepared is not None
            else None
        )
        host.prepare_public_entry(
            config_path,
            release_compose,
            web_image,
            web_nginx_image,
            image_inspector=image_inspector,
            sealed_ingress=sealed_ingress,
        )
        profile, files = _base(root)
        _verify_fresh_project(root, runner, reuse_stopped_state)
        target = _snapshot(root, profile, files, _material(config, profile))
        return _deploy(
            config,
            root,
            target,
            None,
            runner,
            image_inspector,
            smoke_probe,
            bootstrap=True,
        )


def _verify_fresh_project(root, runner, reuse_stopped_state):
    rows = _compose(
        {"compose_file": str(root / "compose.json")},
        runner,
        "ps",
        "--all",
        "--format",
        "json",
    ).stdout.strip()
    _require(rows in (b"", b"[]"), "runtime_changed")
    parent = private_io.open_directory(root)
    try:
        for name in ("redis-data", "antibot-data"):
            if name in os.listdir(parent):
                directory = private_io.open_child_directory(parent, name)
                try:
                    _require(
                        reuse_stopped_state or not os.listdir(directory),
                        "runtime_changed",
                    )
                finally:
                    os.close(directory)
    finally:
        os.close(parent)


def update_public_entry(
    config_path,
    release_compose,
    web_image,
    web_nginx_image,
    *,
    runner=subprocess.run,
    image_inspector=host.inspect_web_image,
    smoke_probe=None,
):
    config = public_entry.load_public_entry_config(Path(config_path))
    with _lock(config.state_root) as root:
        _require(not (root / "pending.json").exists(), "pending_operation")
        state, old = _active(root)
        _verify(config, root, old, image_inspector)
        profile, files = _base(root)
        _verify_route_hashes(
            config_path, public_entry.ROOT, files, POLICY_ASSETS
        )
        candidate = _candidate(
            config,
            release_compose,
            web_image,
            web_nginx_image,
            image_inspector,
            profile,
        )
        _require(
            _same_profile_except_images(candidate, profile), "profile_changed"
        )
        target = _snapshot(root, candidate, files, _material(config, profile))
        if target["generation"] == old["generation"]:
            preflight.verify_bound_backend(old["compose"], runner=runner)
            _verify_runtime_logging(old, runner)
            _run_smoke(config, old, runner, smoke_probe)
            return _report("public_entry_unchanged", state)
        return _deploy(
            config, root, target, old, runner, image_inspector, smoke_probe
        )


def rollback_public_entry(
    config_path,
    *,
    runner=subprocess.run,
    image_inspector=host.inspect_web_image,
    smoke_probe=None,
):
    config = public_entry.load_public_entry_config(Path(config_path))
    with _lock(config.state_root) as root:
        state, current = _active(root)
        previous = state.get("previous_generation")
        if (root / "pending.json").exists():
            pending = _json(root / "pending.json")
            _require(
                set(pending) == {"schema_version", "candidate", "previous"}
                and pending["schema_version"] == 1,
                "snapshot_invalid",
            )
            previous = pending["previous"]
            # active.json is published before pending.json is removed. Both
            # sides of that small interruption window retain the same rollback
            # target; unrelated active/pending generations are never adopted.
            _require(
                previous == current["generation"]
                or (
                    pending["candidate"] == current["generation"]
                    and state.get("previous_generation") == previous
                ),
                "snapshot_invalid",
            )
        _require(previous is not None, "no_previous_version")
        target = _read_snapshot(root, previous)
        result = _deploy(
            config,
            root,
            target,
            current,
            runner,
            image_inspector,
            smoke_probe,
            rollback=True,
        )
        if result["status"] == "public_entry_updated":
            result["status"] = "public_entry_rolled_back"
        return result
