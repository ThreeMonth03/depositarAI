"""Revalidate private restore inputs and inspect the selected local daemon."""

from contextlib import ExitStack, contextmanager
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time

from search.operations import doctor
from search.operations.config import load_config
from search.operations.deployment import credentials
from search.operations.deployment.images import build
from search.operations.deployment.payload import identity, restore
from search.operations.deployment.payload.plan import IMAGE_ROLES
from search.operations.state import locked_state


IMAGE_ERRORS = frozenset(
    "product_package_" + code
    for code in (
        "image_identity_mismatch",
        "image_config_invalid",
        "image_labels_invalid",
        "image_secret_configuration",
        "image_environment_changed",
        "image_source_mismatch",
        "image_source_digest_mismatch",
        "catalog_image_mismatch",
        "registry_digest_mismatch",
    )
)
DRIVER_VERSION = re.compile(r"[0-9]{1,6}(?:\.[0-9]{1,6}){1,3}")
CHECK_ERRORS = (OSError, ValueError, TypeError, subprocess.SubprocessError)


def _report(stage, not_run):
    return {
        "schema_version": 1,
        "stage": stage,
        "status": "blocked",
        "install_complete": False,
        "runtime_install_verified": False,
        "active_changed": False,
        "registry_identity_restore_verified": False,
        "phase_timings_seconds": {},
        "checks": [],
        "not_run": not_run,
    }


def _result(report, name, status, code, **evidence):
    report["checks"].append(
        {"name": name, "status": status, "code": code, **evidence}
    )


def _finish(report):
    if all(item["status"] in {"ok", "warning"} for item in report["checks"]):
        report["status"] = "ok"
    return report


@contextmanager
def _measure(report, phase):
    started = time.monotonic()
    try:
        yield
    finally:
        report["phase_timings_seconds"][phase] = round(
            time.monotonic() - started, 3
        )


def _package(report, options, *, verify_assets):
    configs = None
    with _measure(report, "payload" if verify_assets else "archive"):
        try:
            with restore.authenticated_package(
                options.package,
                options.expected_revision,
                options.expected_manifest_sha256,
            ) as (fd, raw, manifest):
                if verify_assets:
                    restore.verify_retained_payload(
                        fd,
                        options.package,
                        manifest,
                        raw,
                        options.expected_manifest_sha256,
                    )
                else:
                    configs = restore.verify_retained_archive(
                        fd, options.package, manifest
                    )
        except CHECK_ERRORS as error:
            code = str(error)
            if (
                type(error) is not restore.ProductRestoreError
                or code not in restore.ERROR_CODES
            ):
                code = "product_restore_asset_unsafe"
            _result(report, "package", "blocked", code)
            return None
    report.update(
        revision=manifest["revision"],
        catalog_revision=manifest["catalog"]["revision"],
        package_manifest_sha256=options.expected_manifest_sha256,
    )
    _result(
        report,
        "package",
        "ok",
        "payload_verified" if verify_assets else "archive_authenticated",
    )
    return manifest, configs


@contextmanager
def _local_daemons(path, runner):
    if (
        not path.is_absolute()
        or not stat.S_ISSOCK(path.lstat().st_mode)
        or path.resolve() != path
    ):
        raise ValueError("docker_socket_invalid")
    # Never inherit a Docker context, credential store or registry credentials.
    with tempfile.TemporaryDirectory(prefix="depositar-admission-") as client:
        yield (
            build._Docker(client, runner, host="unix://" + str(path)),
            build._Docker(client, runner, host=build.DOCKER_HOST),
        )


def _docker_info(docker, field):
    if docker is None:
        raise ValueError("docker_unavailable")
    raw = docker.call(
        ["info", "--format", "{{json ." + field + "}}"],
        timeout=15,
    )
    value = build._json(raw)
    if type(value) is not str or not value:
        raise ValueError("docker_info_invalid")
    return value


def _daemon_id(docker):
    identifier = _docker_info(docker, "ID")
    if re.fullmatch(r"[A-Za-z0-9:_-]{1,128}", identifier) is None:
        raise ValueError("docker_id_invalid")
    return hashlib.sha256(identifier.encode("ascii")).hexdigest()


def _product_daemon_error(docker, expected):
    try:
        identifier = _daemon_id(docker)
    except CHECK_ERRORS:
        return "docker_product_daemon_unavailable"
    if identifier != expected:
        return "docker_product_daemon_mismatch"
    return None


def _runtime_runner(docker, host_runner):
    def run(argv, *, timeout):
        if argv[0] == "git":
            argv = ["git", "-c", "core.fsmonitor=false", *argv[1:]]
        if argv[0] != "docker":
            return host_runner(argv, timeout=timeout)
        if docker is None:
            raise ValueError("docker_unavailable")
        output = docker.call(argv[1:], timeout=timeout).decode("utf-8")
        return subprocess.CompletedProcess(argv, 0, output, "")

    return run


def _config(report, path, repo_root):
    if path is None:
        _result(report, "configuration", "blocked", "configuration_missing")
        return None
    try:
        return load_config(path, repo_root=repo_root)
    except FileNotFoundError:
        # Configuration validation also opens the referenced private roots.
        code = (
            "configuration_invalid"
            if path.exists()
            else "configuration_missing"
        )
    except CHECK_ERRORS:
        code = "configuration_invalid"
    _result(report, "configuration", "blocked", code)
    return None


def _credentials(report, config):
    try:
        with locked_state(config) as store:
            credentials.read_api_key_authority(config, store)
    except FileNotFoundError:
        _result(report, "credentials", "blocked", "credentials_missing")
    except credentials.CredentialError as error:
        code = (
            "credentials_missing"
            if str(error) == "product_credentials_complete_evidence_missing"
            else "credentials_unverified"
        )
        _result(report, "credentials", "blocked", code)
    except CHECK_ERRORS:
        _result(report, "credentials", "blocked", "credentials_unverified")
    else:
        _result(report, "credentials", "ok", "credentials_verified")


def _driver_tuple(version):
    if DRIVER_VERSION.fullmatch(version) is None:
        raise ValueError("driver_version_invalid")
    parts = tuple(int(part) for part in version.split("."))
    return parts + (0,) * (4 - len(parts))


def _driver(report, gpus, minimum):
    observed = [item for item in gpus if item["role"] != "unassigned"]
    if len(observed) != 4:
        _result(report, "driver", "blocked", "driver_not_observed")
        return
    try:
        compatible = all(
            _driver_tuple(item["driver_version"]) >= _driver_tuple(minimum)
            for item in observed
        )
    except ValueError:
        compatible = False
    if compatible:
        _result(report, "driver", "ok", "driver_minimum_met")
    else:
        _result(report, "driver", "blocked", "driver_minimum_unmet")


def _capacity(report, name, path, minimum):
    try:
        if not path.is_absolute():
            raise ValueError("storage_path_invalid")
        device = path.stat().st_dev
        filesystem = os.statvfs(path)
        available = filesystem.f_bavail * filesystem.f_frsize
    except CHECK_ERRORS:
        _result(report, name, "blocked", "space_unverified")
        return None
    if filesystem.f_flag & os.ST_RDONLY:
        _result(report, name, "blocked", "space_read_only")
        return None
    _result(
        report,
        name,
        "ok" if available >= minimum else "blocked",
        "space_available" if available >= minimum else "space_insufficient",
        available_bytes=available,
        required_bytes=minimum,
    )
    return device, available


def _restore_capacity(report, options, config, docker):
    state = config.state_root
    state = _capacity(
        report,
        "state_capacity",
        state if state.exists() else state.parent,
        options.min_state_free_bytes,
    )
    try:
        docker_root = Path(_docker_info(docker, "DockerRootDir"))
    except CHECK_ERRORS:
        _result(report, "docker_capacity", "blocked", "space_unverified")
        return
    engine = _capacity(
        report,
        "docker_capacity",
        docker_root,
        options.min_docker_free_bytes,
    )
    if state is not None and engine is not None and state[0] == engine[0]:
        required = options.min_state_free_bytes + options.min_docker_free_bytes
        available = min(state[1], engine[1])
        enough = available >= required
        _result(
            report,
            "shared_capacity",
            "ok" if enough else "blocked",
            "space_available" if enough else "space_insufficient",
            available_bytes=available,
            required_bytes=required,
        )


def _check_host(report, options, config, repo_root, runner, docker):
    host = doctor.run_doctor(
        config,
        repo_root=repo_root,
        runner=runner,
        deep_verify=True,
        probe_storage=False,
        inventory=False,
    )
    # Hostnames, GPU UUIDs and model paths belong to the operator's host.
    report["checks"].extend(host["checks"])
    if host["source_revision"] != options.expected_revision:
        _result(report, "restore_source", "blocked", "restore_source_mismatch")
    else:
        _result(report, "restore_source", "ok", "restore_source_verified")
    _driver(report, host["hardware"]["gpus"], options.min_driver_version)
    _restore_capacity(report, options, config, docker)


def _inspect(docker, reference, failure):
    try:
        return docker.inspect(reference)
    except CHECK_ERRORS:
        raise ValueError(failure) from None


def _check_image(manifest, role, entry, inspected):
    identity.check_image(role, entry, inspected, manifest)
    if manifest["image_archive"]["format"] == "docker-save-oci-linux-amd64":
        descriptor = inspected.get("Descriptor")
        if (
            type(descriptor) is not dict
            or descriptor.get("digest") != entry["image_id"]
        ):
            raise ValueError("image_descriptor_mismatch")


def _verify_role(report, docker, manifest, configs, role):
    entry = manifest["images"][role]
    try:
        inspected = _inspect(docker, entry["image_id"], "image_unavailable")
        _check_image(manifest, role, entry, inspected)
        if "reference" in entry:
            resolved = _inspect(
                docker,
                entry["reference"],
                "registry_reference_unavailable",
            )
            _check_image(manifest, role, entry, resolved)
    except ValueError as error:
        code = str(error)
        if code not in IMAGE_ERRORS | {
            "image_unavailable",
            "image_descriptor_mismatch",
            "registry_reference_unavailable",
        }:
            code = "image_config_invalid"
        _result(report, role, "blocked", code)
    else:
        evidence = dict(entry)
        evidence["config_digest"] = configs[entry["image_id"]]
        if "reference" in entry:
            evidence["repo_digest"] = identity.registry_digest(
                entry["reference"]
            )
        _result(report, role, "ok", "image_verified", **evidence)


def _with_daemon(report, socket, runner, phase, action, *, check_host=False):
    with _measure(report, phase), ExitStack() as stack:
        try:
            docker, product_docker = stack.enter_context(
                _local_daemons(socket, runner)
            )
            identifier = _daemon_id(docker)
        except CHECK_ERRORS:
            _result(report, "daemon", "blocked", "docker_failed")
            if check_host:
                action(None)
            return
        # Later product operations use the fixed endpoint, even if this
        # socket is an alias. Probe only when both reach the same daemon.
        code = _product_daemon_error(product_docker, identifier)
        if code is not None:
            _result(report, "daemon", "blocked", code)
            if check_host:
                report["not_run"].append("host_preflight")
            return
        action(docker)
        try:
            unchanged = _daemon_id(docker) == identifier
        except CHECK_ERRORS:
            unchanged = False
        if not unchanged:
            _result(report, "daemon", "blocked", "docker_daemon_changed")
            return
        code = _product_daemon_error(product_docker, identifier)
        if code is not None:
            _result(report, "daemon", "blocked", code)
            return
    report["daemon_id_sha256"] = identifier
    _result(report, "daemon", "ok", "docker_verified")


def _source_root(report, restored_source, repo_root):
    if restored_source is None:
        return repo_root
    git_dir = restored_source / ".git"
    try:
        if restored_source.is_absolute() and (
            git_dir.is_dir() and git_dir.resolve() == git_dir
        ):
            return restored_source
    except OSError:
        pass
    _result(report, "restore_source", "blocked", "restore_source_unavailable")
    return None


def preflight(
    options,
    *,
    repo_root,
    host_runner=doctor.subprocess_runner,
    docker_runner=None,
):
    """Check restore prerequisites without allocating a GPU or container."""
    report = _report(
        "restore_preflight",
        [
            "container_mount_probe",
            "image_load",
            "loaded_image_verification",
            "registry_access",
            "gpu_execution",
            "data_restore",
            "service_activation",
        ],
    )
    _package(report, options, verify_assets=True)
    with _measure(report, "private_configuration"):
        config = _config(report, options.config, repo_root)
        if config is not None:
            _credentials(report, config)
    source = _source_root(report, options.restored_source, repo_root)
    if config is None or source is None:
        report["not_run"].append("host_preflight")
        return report

    def check(docker):
        _check_host(
            report,
            options,
            config,
            source,
            _runtime_runner(docker, host_runner),
            docker,
        )

    _with_daemon(
        report,
        options.docker_socket,
        docker_runner,
        "host_preflight",
        check,
        check_host=True,
    )
    return _finish(report)


def verify_loaded(options, *, docker_runner=None):
    """Verify loaded immutable images without pulling, loading or tagging."""
    report = _report(
        "loaded_image_verification",
        [
            "non_image_payload_revalidation",
            "host_preflight",
            "image_load",
            "registry_access",
            "gpu_execution",
            "data_restore",
            "service_activation",
        ],
    )
    package = _package(report, options, verify_assets=False)
    if package is None:
        report["not_run"].append("loaded_image_verification")
        return report
    manifest, configs = package

    def check(docker):
        for role in IMAGE_ROLES:
            _verify_role(report, docker, manifest, configs, role)

    _with_daemon(
        report, options.docker_socket, docker_runner, "loaded_images", check
    )
    if not any(item["name"] in IMAGE_ROLES for item in report["checks"]):
        report["not_run"].append("loaded_image_verification")
    _finish(report)
    report["registry_identity_restore_verified"] = report["status"] == "ok"
    return report
