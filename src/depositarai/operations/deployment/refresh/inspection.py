"""Read the refresh account's files without taking the refresh lock."""

import os
import pwd
import re
import shlex
from collections.abc import Mapping
from contextlib import suppress
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.catalog.index_name import GENERATION
from depositarai.operations import refresh_policy
from depositarai.operations.deployment.opensearch_tls import read_bounded
from depositarai.operations.deployment.release import units
from depositarai.serialization import strict_json

from . import record, status

ERRORS = (
    OSError,
    ValueError,
    LookupError,
    TypeError,
    AttributeError,
    RecursionError,
)
COMMAND = "python3 scripts/depositarai.py site"
# sudo sets a PATH of its own, without our Helm and Python.
KEEP_PATH = 'env "PATH=$PATH"'
MISSING_SETTINGS = refresh_policy.next_step(
    {"reason": "k3s_refresh_settings_missing"}
)["next_step"]


def settings_file(path: Path):
    """Read a refresh configuration, even without environment."""
    data = strict_json(read_bounded(path, record.MAX_BYTES))
    namespace = data.get("environment", {}).get(
        "SITE_NAMESPACE", record.LEGACY_NAMESPACE
    )
    root = Path(data["root"])
    if not root.is_absolute() or not str(root).isprintable():
        raise ValueError
    return namespace, root, data


def _account(path: Path):
    return pwd.getpwuid(path.stat().st_uid)


def _config_from_unit():
    """The host has one scheduled result, owned by the refresh account."""
    directory = units.user_unit_directory()
    if not (directory / units.SERVICE).exists():
        owner = _account(status.STATUS_FILE.parent)
        if owner.pw_uid != os.geteuid():
            directory = Path(owner.pw_dir) / ".config/systemd/user"
    config = units.installed_refresh(directory=directory)[1]
    if not config.is_absolute() or not str(config).isprintable():
        raise ValueError
    return config


def _journal(root: Path):
    fd = private_io.open_directory(root)
    try:
        return record.read_record(fd)
    finally:
        os.close(fd)


# Remove after 2027-03-31: the original installer left the refresh
# outside storage.folder and the first release drops refresh.root.
def separate_refresh(
    folder: Path, config: Path | None, installed: str | None, namespace: str
) -> Path | None:
    """Recognize the old layout before and after the Helm values move."""
    if installed:
        return Path(installed)
    if (folder / record.SETTINGS).exists():
        return None
    try:
        path = _config_from_unit()
        if path.name != "settings.json" or (config and path != config):
            return None
        named, root, _ = settings_file(path)
    except ERRORS:
        return None
    return root if named == namespace and root == path.parent else None


def _serving_catalog_day(
    state: Mapping[str, Any], uid: str, slot: str, manifest: str | None
):
    # The selector may already have moved while the journal still says pending.
    if not manifest:
        return None
    matches = [
        item
        for key in ("active", "pending")
        if (item := state.get(key))
        and item["slot"] == slot
        and item.get("manifest") == manifest
    ]
    if state.get("service_uid", uid) != uid or len(matches) != 1:
        raise record.RefreshStateError("k3s_refresh_journal_mismatch")
    if not matches[0].get("catalog_day"):
        return None
    return date.fromisoformat(matches[0]["catalog_day"]).isoformat()


def _outcome(root: Path, state: Mapping[str, Any]):
    last = status.last_refresh(state)
    if last and last["status"] == "interrupted":
        # Recheck both files under a shared lock. A writer could have
        # finished or started another attempt since the first read.
        started = last["started_on"]
        fd = private_io.open_directory(root)
        try:
            with status.running(fd, shared=True):
                last = status.last_refresh(record.read_record(fd))
        except FileNotFoundError:
            last = status.last_refresh(record.read_record(fd))
        except BlockingIOError:
            attempt = private_io.read_file(
                fd, status.ATTEMPT, mode=0o600, max_bytes=32
            )
            if attempt.decode("ascii") == state.get("scheduled_attempt"):
                return {
                    "status": "in_progress",
                    "started_on": started,
                }
            last = status.last_refresh(record.read_record(fd))
        finally:
            os.close(fd)
    if not last:
        return None
    if last["status"] == "interrupted":
        return {"status": "interrupted", "started_on": last["started_on"]}
    ended = datetime.fromisoformat(last["ended_at"])
    result = {
        "status": last["status"],
        "ended_at": ended.astimezone(timezone.utc).isoformat(),
    }
    for key in (
        "reason",
        "missing_bytes",
        "space_error",
        "file_limit",
        "download_failed_since",
        "files_since",
        "files_nights",
    ):
        if key in last:
            result[key] = last[key]
    return result


def _hint(account: str, namespace: str):
    user = shlex.quote(account)
    return f"sudo -Hu {user} {KEEP_PATH} {COMMAND} --namespace {namespace}"


def _binding(
    report: dict[str, Any],
    config: Path,
    folder: Path | None,
):
    owner = _account(folder or config)
    try:
        named, root, data = settings_file(config)
    except PermissionError:
        if folder:
            report["settings_folder"] = str(config.parent)
            report["refresh_config"] = str(config)
        report["refresh_account"] = owner.pw_name
        raise
    if named != report["namespace"] or (folder and root != folder):
        raise ValueError
    report["settings_folder"] = str(config.parent)
    report["refresh_config"] = str(config)
    report["refresh_root"] = str(root)
    owner = _account(root)
    report["refresh_account"] = owner.pw_name
    return root, data, owner


def inspect(
    report: dict[str, Any],
    config: Path | None,
    folder: Path | None,
    service: Mapping[str, Any],
    manifest: str | None,
):
    """Bind the local record to the namespace, Service and manifest."""
    namespace = report["namespace"]
    if folder:
        report["refresh_root"] = str(folder)
    try:
        if config is None:
            config = (
                folder / record.SETTINGS if folder else _config_from_unit()
            )
        root, data, owner = _binding(report, config, folder)
        _local(report, root, data, service, manifest, owner)
    except PermissionError:
        account = report["refresh_account"]
        report["hint"] = (
            _hint(account, namespace)
            if account
            else f"sudo {KEEP_PATH} {COMMAND} --namespace {namespace}"
        )
    except FileNotFoundError:
        report["hint"] = MISSING_SETTINGS
    except record.RefreshStateError as error:
        report["hint"] = refresh_policy.next_step({"error_code": str(error)})[
            "next_step"
        ]
    except ERRORS:
        report["hint"] = "Check the refresh settings and journal."


def _local(
    report: dict[str, Any],
    root: Path,
    data: Mapping[str, Any],
    service: Mapping[str, Any],
    manifest: str | None,
    owner: pwd.struct_passwd,
):
    try:
        state = _journal(root)
    except FileNotFoundError:
        state = record.first_state(data["seed"], service)
    uid = service["metadata"]["uid"]
    if "pending" not in state:
        record.require_current(state, service)
    report["catalog_day"] = _serving_catalog_day(
        state, uid, report["slot"], manifest
    )
    report["pending"] = "pending" in state
    if "retiring" in state and state.get("service_uid") == uid:
        slot = state["retiring"]["slot"]
        if re.fullmatch(GENERATION, slot):
            report["retiring"] = slot
    other = owner.pw_name if owner.pw_uid != os.geteuid() else None
    with suppress(*ERRORS):
        report["visibility_timer"], _ = units.timer_state(
            other, units._timer(units.VISIBILITY)
        )
    try:
        report["timer"], report["next_refresh"] = units.timer_state(other)
        if report["timer"] == "on" and "embedding" not in data:
            report["hint"] = (
                "The timer is on, but the settings turn the refresh off. "
                "Check the timer and its settings."
            )
        elif report["timer"] == "off" and "embedding" in data:
            report["hint"] = (
                "The timer is off, but the settings enable the refresh."
            )
    except ERRORS:
        report["hint"] = _hint(owner.pw_name, report["namespace"])
    if "embedding" in data:
        with suppress(FileNotFoundError):
            if _account(status.STATUS_FILE.parent).pw_uid == owner.pw_uid:
                report["last_refresh"] = _outcome(root, state)
