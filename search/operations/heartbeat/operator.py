"""Connect product configuration, user units and the office SSH installer."""

import os
import re
import ssl
import subprocess
import sys
from base64 import b64encode
from dataclasses import asdict
from io import BytesIO
from pathlib import Path
from shlex import join
from time import monotonic
from zipfile import ZIP_DEFLATED, ZipFile

from search.operations.deployment import k3s_refresh_status
from search.operations.heartbeat import runner, settings, units
from search.operations.shared.paths import repository_root
from search.serialization import canonical_json, strict_json

ROOT = repository_root()
SSH_TARGET = re.compile(
    r"(?:[A-Za-z0-9_][A-Za-z0-9_.-]*@)?[A-Za-z0-9][A-Za-z0-9_.-]{0,252}"
)
_CA_LIMIT = 32 * 1024
_OFFICE_STATES = {"no_receipt", "receipt_unavailable", "not_installed"}
ERROR_CODES = frozenset(
    {
        "heartbeat_office_ssh_invalid",
        "heartbeat_office_ssh_failed",
        "heartbeat_office_ca_invalid",
        "heartbeat_install_failed",
        "heartbeat_run_failed",
        "heartbeat_busy",
        "heartbeat_unit_conflict",
        "heartbeat_install_directory_unsafe",
        "heartbeat_unit_argument_invalid",
    }
)
_VM_SOURCE_FILES = (
    "search/__init__.py",
    "search/serialization.py",
    "search/operations/__init__.py",
    "search/operations/deployment/__init__.py",
    "search/operations/deployment/frontend/__init__.py",
    "search/operations/deployment/frontend/health.py",
    "search/operations/heartbeat/__init__.py",
    "search/operations/heartbeat/incident.py",
    "search/operations/heartbeat/runner.py",
    "search/operations/heartbeat/settings.py",
    "search/operations/heartbeat/units.py",
    "search/operations/shared/__init__.py",
    "search/operations/shared/private_io.py",
)


class HeartbeatOperationError(ValueError):
    """A fixed, sanitized operator diagnostic."""


def _bundle():
    stream = BytesIO()
    with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr(
            "__main__.py",
            "from search.operations.heartbeat.runner import vm_main\n"
            "raise SystemExit(vm_main())\n",
        )
        for path in _VM_SOURCE_FILES:
            archive.write(ROOT / path, path)
    return stream.getvalue()


def _office_ca(path):
    if path is None:
        return None
    try:
        with path.open("rb") as stream:
            pem = stream.read(_CA_LIMIT + 1).decode("ascii")
        if len(pem) > _CA_LIMIT or "PRIVATE KEY" in pem:
            raise ValueError
        ssl.create_default_context(cadata=pem)
    except (OSError, ValueError):
        raise HeartbeatOperationError("heartbeat_office_ca_invalid") from None
    return pem


def _office_origin(config):
    entry = config.native_public_entry
    return settings.office_origin(entry.origin if entry is not None else None)


def _office_payload(config, heartbeat, path):
    origin = _office_origin(config)
    ca = _office_ca(path)
    urls = settings.read_urls(heartbeat.urls_file, heartbeat.allowed_hosts)
    schedule = asdict(heartbeat.office_vm)
    probe = {
        "origin": origin,
        "allowed_hosts": list(heartbeat.allowed_hosts),
        "schedule": schedule,
        "ca": ca,
    }
    files = {
        "heartbeat.pyz": _bundle(),
        "probe.json": canonical_json(probe),
        "urls.json": canonical_json({"office_vm": urls["office_vm"]}),
    }
    return canonical_json(
        {
            **schedule,
            **{name: b64encode(data).decode() for name, data in files.items()},
        }
    )


def _ssh_command(action, target):
    if not SSH_TARGET.fullmatch(target):
        raise HeartbeatOperationError("heartbeat_office_ssh_invalid")
    installer = Path(units.__file__).read_text(encoding="utf-8")
    remote = join(
        ["/usr/bin/python3", "-I", "-S", "-B", "-c", installer, action]
    )
    return [
        "/usr/bin/ssh",
        "-T",
        "-a",
        "-x",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "UpdateHostKeys=no",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "PermitLocalCommand=no",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "ControlMaster=no",
        "-o",
        "ControlPath=none",
        "--",
        target,
        remote,
    ]


def _office(action, target, data=b""):
    command = _ssh_command(action, target)
    try:
        result = subprocess.run(
            command,
            input=data,
            stdout=subprocess.PIPE
            if action == "status"
            else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=80 if action != "status" else 15,
        )
    except (OSError, subprocess.SubprocessError):
        raise HeartbeatOperationError("heartbeat_office_ssh_failed") from None
    return result.stdout


def _office_status(target):
    try:
        raw = _office("status", target)
        value = strict_json(raw) if len(raw) <= 4096 else None
        if type(value) is dict:
            state = value.get("state")
            if state == "available":
                del value["state"]
                return {"state": state, **runner.validate_receipt(value)}
            if value.keys() == {"state"} and isinstance(state, str):
                if state in _OFFICE_STATES:
                    return value
    except (ValueError, RecursionError):
        pass
    return {"state": "receipt_unavailable"}


def heartbeat_report(config, target=None):
    heartbeat = config.heartbeat
    if heartbeat is None or not heartbeat.enabled:
        return {"configuration": "disabled"}
    code, urls = "ok", {}
    try:
        urls = settings.read_urls(heartbeat.urls_file, heartbeat.allowed_hosts)
        _office_origin(config)
    except settings.HeartbeatSettingsError as error:
        code = str(error)
    report = {
        "configuration": "ready" if code == "ok" else "incomplete",
        "code": code,
        "host": runner.delivery_status(config.state_root / "heartbeat"),
        "office_vm": {"state": "remote"}
        if target is None
        else _office_status(target),
    }
    if settings.REFRESH_CHECK in urls:
        report["refresh"] = k3s_refresh_status.check()
    return report


def _host(action, config, config_path, heartbeat):
    root = Path.home() / ".config"
    kwargs = {}
    if action == "install":
        settings.read_urls(heartbeat.urls_file, heartbeat.allowed_hosts)
        kwargs["unit_files"] = units.render(
            units.HOST_UNIT,
            [
                sys.executable,
                "-I",
                "-S",
                "-B",
                ROOT / "scripts/depositarai.py",
                "--config",
                config_path.absolute(),
                "heartbeat",
                "run-host",
            ],
            heartbeat.host.interval_seconds,
            heartbeat.host.timeout_seconds,
            check_name=heartbeat.host.name,
        )
    try:
        if action == "install":
            os.close(runner.open_state(config.state_root / "heartbeat"))
        units.configure(action, root, units.HOST_UNIT, **kwargs)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        code = str(error)
        if type(error) is not ValueError or code not in ERROR_CODES:
            code = "heartbeat_install_failed"
        raise HeartbeatOperationError(code) from None


def _run_host(config, heartbeat):
    from search.operations.deployment.frontend.health import LOOPBACK_PORT

    deadline = monotonic() + heartbeat.host.timeout_seconds * 0.9
    urls = settings.read_urls(heartbeat.urls_file, heartbeat.allowed_hosts)
    worker = runner.host_worker()
    try:
        result = runner.run_once(
            config.state_root / "heartbeat",
            worker,
            urls["host"],
            f"http://127.0.0.1:{LOOPBACK_PORT}",
            heartbeat.host_check == "frontend",
            heartbeat.host.timeout_seconds,
        )
    except runner.HeartbeatBusy:
        raise HeartbeatOperationError("heartbeat_busy") from None
    except (OSError, ValueError):
        raise HeartbeatOperationError("heartbeat_run_failed") from None
    deliveries = {result["last_attempt"]["delivery"]}
    if url := urls.get(settings.REFRESH_CHECK):
        # The home page result goes first, so this check cannot delay it.
        code = k3s_refresh_status.check()
        delivery = runner.deliver(worker, url, code, deadline)
        result["refresh"] = {"code": code, "delivery": delivery}
        deliveries.add(delivery)
    status = "ok" if deliveries == {"delivered"} else "blocked"
    return {"status": status, **result}


def command(config, options):
    action, endpoint = options.heartbeat_action.split("-", 1)
    heartbeat = config.heartbeat
    if action in ("run", "install") and (
        heartbeat is None or not heartbeat.enabled
    ):
        return {"status": "disabled"}
    if action == "run":
        return _run_host(config, heartbeat)
    if endpoint == "host":
        _host(action, config, options.config, heartbeat)
    else:
        data = (
            _office_payload(config, heartbeat, options.office_ca)
            if action == "install"
            else b""
        )
        _office(action, options.ssh_target, data)
    return {
        "status": {
            "install": "installed",
            "disable": "disabled",
            "remove": "removed",
        }[action]
    }
