"""Manage only the dedicated heartbeat systemd user units.

The office installer runs this source through the operator's existing SSH
session. It intentionally uses only the standard library.
"""

import fcntl
import json
import os
import stat
import subprocess
import sys
import tempfile
from base64 import b64decode
from contextlib import contextmanager, suppress
from pathlib import Path

_OWNER = b"# Managed by depositarai heartbeat\n"
_OFFICE_MARKER = ".managed"
_OFFICE_LIMIT = 512 * 1024
VM_OWNER = "depositarai heartbeat"
VM_FILES = ("heartbeat.pyz", "probe.json", "urls.json")
VM_ROOT = "depositarai-heartbeat-office"
VM_UNIT = "depositarai-heartbeat-office-vm"
HOST_UNIT = "depositarai-heartbeat-host"


def _unit_value(value):
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("heartbeat_unit_argument_invalid")
    return value.replace("%", "%%")


def _argument(value):
    escaped = _unit_value(value).replace("\\", "\\\\").replace('"', '\\"')
    return '"' + escaped.replace("$", "$$") + '"'


def render(name, argv, interval, timeout, *, check_name):
    exec_start = " ".join(_argument(str(value)) for value in argv)
    label = _unit_value(check_name)
    service = (
        f"[Unit]\nDescription=Depositar AI heartbeat ({label})\n\n"
        "[Service]\nType=oneshot\n"
        f"ExecStart={exec_start}\nTimeoutStartSec={timeout}s\n"
        "TimeoutStopSec=1s\nKillMode=control-group\nUMask=0077\n"
        "NoNewPrivileges=yes\nLimitCORE=0\n"
    )
    timer = (
        f"[Unit]\nDescription=Schedule Depositar AI heartbeat ({label})\n\n"
        f"[Timer]\nOnActiveSec=5s\nOnUnitActiveSec={interval}s\n"
        f"AccuracySec=1s\nUnit={name}.service\n\n"
        "[Install]\nWantedBy=timers.target\n"
    )
    return {
        name + ".service": _OWNER + service.encode(),
        name + ".timer": _OWNER + timer.encode(),
    }


def _directory(path, *, mode, create=True):
    if path.resolve() != path:
        raise ValueError("heartbeat_install_directory_unsafe")
    if create:
        path.mkdir(mode=mode, parents=True, exist_ok=True)
    info = path.lstat()
    if (
        path.resolve() != path
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o022
        or (mode == 0o700 and stat.S_IMODE(info.st_mode) != mode)
    ):
        raise ValueError("heartbeat_install_directory_unsafe")


def _write(path, data, *, replace=True):
    fd, name = tempfile.mkstemp(prefix=".heartbeat-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            os.replace(name, path)
        else:
            os.link(name, path, follow_symlinks=False)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(name)


@contextmanager
def _locked(root):
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _systemctl(*args):
    subprocess.run(
        ["/usr/bin/systemctl", "--user", *args],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=20,
        check=True,
    )


def _has_marker(path, stream):
    if path.suffix != ".json":
        return stream.read(len(_OWNER)) == _OWNER
    raw = stream.read(_OFFICE_LIMIT + 1)
    if len(raw) > _OFFICE_LIMIT:
        return False
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        return False
    return type(value) is dict and value.get("managed_by") == VM_OWNER


def _owned(path, *, private=False):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return False
    except OSError:
        raise ValueError("heartbeat_unit_conflict") from None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_nlink != 1
            or info.st_mode & 0o022
            or (private and stat.S_IMODE(info.st_mode) != 0o600)
            or not _has_marker(path, stream)
        ):
            raise ValueError("heartbeat_unit_conflict")
    return True


def _halt(timer, service, *, disable_timer):
    has_timer, has_service = _owned(timer), _owned(service)
    if has_timer:
        args = ("disable", "--now") if disable_timer else ("stop",)
        _systemctl(*args, timer.name)
    if has_service:
        _systemctl("stop", service.name)
    return has_timer or has_service


def _install_units(unit_root, timer, unit_files, files):
    for path, data in (files or {}).items():
        _write(path, data, replace=_owned(path, private=True))
    for filename, data in unit_files.items():
        _write(unit_root / filename, data)
    _systemctl("daemon-reload")
    _systemctl("enable", "--now", timer.name)


def configure(
    action,
    root,
    name,
    *,
    unit_files: dict[str, bytes] | None = None,
    files=None,
):
    if unit_files is None:
        if action == "install":
            raise ValueError("heartbeat_install_failed")
        unit_files = {}
    unit_root = root / "systemd" / "user"
    service = unit_root / (name + ".service")
    timer = unit_root / (name + ".timer")
    if action != "install" and not unit_root.exists() and not files:
        return
    _directory(unit_root, mode=0o755)
    with _locked(unit_root):
        installed = _halt(timer, service, disable_timer=action != "install")
        if action == "install":
            _install_units(unit_root, timer, unit_files, files)
        elif action == "remove":
            for path in (timer, service):
                path.unlink(missing_ok=True)
            for path in files or ():
                if _owned(path, private=True):
                    path.unlink(missing_ok=True)
            if installed:
                _systemctl("daemon-reload")


def _create_office_root(root):
    _directory(root.parent, mode=0o755)
    try:
        root.mkdir(mode=0o700)
    except FileExistsError:
        return False
    return True


def _office_source(name, encoded):
    data = b64decode(encoded, validate=True)
    if name.endswith(".pyz"):
        # Python loads the ZIP from its end-of-directory record.
        return _OWNER + data
    payload = json.loads(data)
    return json.dumps({**payload, "managed_by": VM_OWNER}).encode("ascii")


def _office_install(root):
    bundle = root / VM_FILES[0]
    payload = json.loads(sys.stdin.buffer.read(_OFFICE_LIMIT))
    sources = {
        root / key: _office_source(key, payload[key]) for key in VM_FILES
    }
    unit_files = render(
        VM_UNIT,
        ["/usr/bin/python3", "-I", "-S", "-B", bundle, "run"],
        payload["interval_seconds"],
        payload["timeout_seconds"],
        check_name=payload["name"],
    )
    configure(
        "install", root.parent, VM_UNIT, unit_files=unit_files, files=sources
    )


def _office_status(bundle):
    if bundle is None:
        print('{"state":"not_installed"}')
        return
    subprocess.run(
        ["/usr/bin/python3", "-I", "-S", "-B", bundle, "status"],
        timeout=8,
        check=True,
    )


def _office_apply(action):
    config_home = Path.home() / ".config"
    root = config_home / VM_ROOT
    created = action == "install" and _create_office_root(root)
    if not os.path.lexists(root) and action != "install":
        if action == "status":
            _office_status(None)
        else:
            configure(action, config_home, VM_UNIT)
        return
    _directory(root, mode=0o700, create=False)
    with _locked(root):
        marker = root / _OFFICE_MARKER
        if created:
            _write(marker, _OWNER, replace=False)
        if not _owned(marker, private=True):
            raise ValueError("heartbeat_install_directory_conflict")
        owned = tuple(
            path
            for name in VM_FILES
            if _owned(path := root / name, private=True)
        )
        if action == "status":
            bundle = root / VM_FILES[0]
            _office_status(bundle if bundle in owned else None)
        elif action == "install":
            _office_install(root)
        else:
            configure(action, config_home, VM_UNIT, files=owned)


if __name__ == "__main__":
    try:
        _office_apply(sys.argv[1])
    except Exception:  # noqa: BLE001
        # The remote entry point emits a fixed failure exit message.
        sys.exit("heartbeat_office_operation_failed")
