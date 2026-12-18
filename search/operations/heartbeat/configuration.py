"""Project the host and office heartbeat inputs from existing config files."""

import os
import stat
from dataclasses import dataclass
from pathlib import Path

from search.operations.heartbeat import settings
from search.operations.shared import config_file, private_io
from search.serialization import strict_json


@dataclass(frozen=True)
class PublicOrigin:
    origin: str


@dataclass(frozen=True)
class HeartbeatConfig:
    state_root: Path
    heartbeat: settings.Heartbeat | None
    native_public_entry: PublicOrigin | None


def _public_origin(value):
    if value is None:
        return None
    code = "heartbeat_office_origin_invalid"
    if type(value) is not str or not Path(value).is_absolute():
        raise settings.HeartbeatSettingsError(code)
    path = Path(value)
    try:
        parent = private_io.open_directory(path.parent)
        try:
            mode = stat.S_IMODE(
                os.stat(
                    path.name, dir_fd=parent, follow_symlinks=False
                ).st_mode
            )
            if mode not in (0o400, 0o600):
                raise ValueError(code)
            data = strict_json(
                private_io.read_file(
                    parent,
                    path.name,
                    mode=mode,
                    max_bytes=config_file.MAX_CONFIG_BYTES,
                )
            )
        finally:
            os.close(parent)
    except (OSError, ValueError, RecursionError):
        raise settings.HeartbeatSettingsError(code) from None
    if type(data) is not dict or data.get("schema_version") != 1:
        raise settings.HeartbeatSettingsError(code)
    return PublicOrigin(settings.office_origin(data.get("public_origin")))


def load(path, *, repo_root, inspect_office=True):
    """Load heartbeat settings and state without admitting a deployment."""
    _, value = config_file.read_product_document(path)
    if type(value) is not dict or "state_root" not in value:
        raise ValueError("product_config_fields")
    if (
        type(value.get("schema_version")) is not int
        or value["schema_version"] != 2
    ):
        raise ValueError("product_config_schema")
    home = Path.home()
    state = config_file.root_path(
        value["state_root"], repo_root=repo_root, home=home
    )
    config_file.directory(
        state if state.exists() else state.parent, os.geteuid(), private=True
    )
    heartbeat = (
        settings.parse(value["heartbeat"], home)
        if "heartbeat" in value
        else None
    )
    entry = None
    if inspect_office and heartbeat is not None and heartbeat.enabled:
        entry = _public_origin(value.get("native_public_entry"))
    return HeartbeatConfig(state, heartbeat, entry)
