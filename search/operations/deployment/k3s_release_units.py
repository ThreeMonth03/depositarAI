"""Reconcile the refresh account's systemd units with the release checkout."""

import json
import os
import re
import shlex
from configparser import ConfigParser, Error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from search.operations.deployment.k3s_refresh_record import NAMESPACE
from search.operations.deployment.k3s_release_commands import (
    ReleaseError,
    _require,
    _run,
)
from search.serialization import strict_json

SERVICE = "depositarai-k3s-refresh.service"
TIMER = "depositarai-k3s-refresh.timer"
_SYSTEMD = "org.freedesktop.systemd1"
UNIT_FIELDS = {
    SERVICE: ("Service", ("TimeoutStartSec", "WorkingDirectory", "ExecStart")),
    TIMER: ("Timer", ("OnCalendar",)),
}


def _path_value(path):
    value = str(path)
    _require(
        path.is_absolute() and not re.search(r"[\x00-\x1f\x7f]", value),
        "invalid refresh unit path",
    )
    return value.replace("%", "%%")


def _exec_path(path):
    return json.dumps(_path_value(path).replace("$", "$$"), ensure_ascii=False)


def render_units(checkout, python, config):
    """Render both repository units while retaining their other directives."""
    source = checkout / "deploy/systemd"
    template = (source / f"{SERVICE}.example").read_bytes().decode("utf-8")
    directory = _path_value(checkout)
    _require(
        directory.rstrip() == directory and not directory.endswith("\\"),
        "invalid refresh working directory",
    )
    values = {
        "/absolute/pinned/operator-source/scripts/k3s_refresh.py": _exec_path(
            checkout / "scripts/k3s_refresh.py"
        ),
        "/absolute/pinned/operator-source": directory,
        "/usr/bin/python3.13": _exec_path(python),
        "/absolute/private/k3s-refresh.json": _exec_path(config),
    }
    _require(
        all(placeholder in template for placeholder in values),
        "refresh service template placeholders",
    )
    pattern = "|".join(map(re.escape, values))
    service = re.sub(pattern, lambda match: values[match[0]], template)
    return {SERVICE: service.encode(), TIMER: (source / TIMER).read_bytes()}


def _properties(name, data):
    section, fields = UNIT_FIELDS[name]
    unit = ConfigParser(interpolation=None, strict=False)
    try:
        unit.read_string(data.decode("utf-8"))
    except (Error, UnicodeError):
        return {}
    return {field: unit.get(section, field, fallback="") for field in fields}


def installed_refresh():
    """Return the Python and the settings file of the installed service."""
    path = user_unit_directory() / SERVICE
    _require(path.is_file(), f"{SERVICE} is not installed")
    unit = _properties(SERVICE, path.read_bytes())
    command = unit["ExecStart"].replace("%%", "%").replace("$$", "$")
    python, *_, config, _ = shlex.split(command)
    return Path(python), Path(config)


def unit_drift(unit_dir, rendered):
    """Return drift by unit, including edits outside the release directives."""
    drift = {}
    for name, desired in rendered.items():
        try:
            installed = (unit_dir / name).read_bytes()
        except FileNotFoundError:
            installed = b""
        expected = _properties(name, desired)
        _require(expected and all(expected.values()), "refresh unit template")
        actual = _properties(name, installed)
        fields = [key for key in expected if actual.get(key) != expected[key]]
        if installed != desired:
            drift[name] = [*fields, "bytes"]
    return drift


def user_unit_directory():
    config = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    directory = Path(config) / "systemd/user"
    _require(directory.is_absolute(), "invalid systemd user unit directory")
    return directory


def _replace_file(path, data):
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def _systemd(tool, scope, action, args):
    return _run(
        tool,
        scope,
        action,
        args,
        timeout=20,
        env_extra={
            "XDG_RUNTIME_DIR": os.environ.get("XDG_RUNTIME_DIR")
            or f"/run/user/{os.getuid()}",
            "LC_ALL": "C",
        },
    )


def _systemctl(action, *args):
    return _systemd("systemctl", ("--user", "--timestamp=utc"), action, args)


def _show(name, *fields):
    raw = _systemctl("show", "--property=" + ",".join(fields), name)
    lines = raw.decode().splitlines()
    properties = dict(line.split("=", 1) for line in lines if "=" in line)
    _require(
        len(properties) == len(lines) and properties.keys() == set(fields),
        f"{name} {', '.join(fields)} read-back mismatch",
    )
    return properties


def require_stopped_refresh():
    """Refuse a release while the nightly refresh runs or can start."""
    for name in (SERVICE, TIMER):
        live = _show(name, "ActiveState", "UnitFileState")
        _require(
            live["ActiveState"] in {"inactive", "failed"}
            and not live["UnitFileState"].startswith("enabled"),
            f"run systemctl --user disable --now {TIMER}, and wait until "
            f"{SERVICE} ends",
        )


def _loaded(name, unit_dir, *fields):
    live = _show(name, "FragmentPath", "DropInPaths", *fields)
    _require(
        live["FragmentPath"] == str(unit_dir / name),
        f"{name} FragmentPath mismatch",
    )
    _require(not live["DropInPaths"], f"{name} DropInPaths must be empty")
    return live


def _exec_matches(argv):
    # systemctl flattens argv[]. The structured property preserves paths with
    # spaces as single arguments.
    args = (
        _SYSTEMD,
        "/org/freedesktop/systemd1/unit/depositarai_2dk3s_2drefresh_2eservice",
        _SYSTEMD + ".Service",
        "ExecStart",
    )
    raw = _systemd("busctl", ("--user", "--json=short"), "get-property", args)
    rows = strict_json(raw)["data"]
    return len(rows) == 1 and rows[0][:3] == [argv[0], argv, False]


def _verify_loaded(unit_dir, rendered):
    service = _loaded(
        SERVICE, unit_dir, "ExecStart", "WorkingDirectory", "TimeoutStartUSec"
    )
    expected = _properties(SERVICE, rendered[SERVICE])
    argv = shlex.split(expected["ExecStart"].replace("%%", "%"))
    command = f"{{ path={argv[0]} ; argv[]={' '.join(argv)} ; "
    _require(
        service["ExecStart"].startswith(command) and _exec_matches(argv),
        f"{SERVICE} ExecStart mismatch",
    )
    _require(
        service["WorkingDirectory"]
        == expected["WorkingDirectory"].replace("%%", "%"),
        f"{SERVICE} WorkingDirectory mismatch",
    )
    timing = _systemd(
        "systemd-analyze", (), "timespan", (expected["TimeoutStartSec"],)
    )
    _require(
        timing.decode().splitlines()[-1].strip()
        == f"Human: {service['TimeoutStartUSec']}",
        f"{SERVICE} TimeoutStartUSec mismatch",
    )
    timer = _loaded(TIMER, unit_dir, "TimersCalendar")
    calendar = _properties(TIMER, rendered[TIMER])["OnCalendar"]
    _require(
        re.fullmatch(
            r"\{ OnCalendar="
            + re.escape(calendar)
            + r" ; next_elapse=[^{}]+ \}",
            timer["TimersCalendar"],
        ),
        f"{TIMER} TimersCalendar mismatch",
    )


def _next_elapse():
    now = datetime.now(timezone.utc)
    expected = now.replace(hour=19, minute=30, second=0, microsecond=0)
    if expected <= now:
        expected += timedelta(days=1)
    next_elapse = _show(TIMER, "NextElapseUSecRealtime")[
        "NextElapseUSecRealtime"
    ]
    _require(
        next_elapse == expected.strftime("%a %Y-%m-%d %H:%M:%S UTC"),
        f"{TIMER} NextElapseUSecRealtime is not the next 19:30 UTC",
    )
    return next_elapse


def install_units(unit_dir, rendered):
    """Check the manager, publish changes and verify the effective schedule."""
    drift = unit_drift(unit_dir, rendered)
    _systemctl("show-environment")
    if drift:
        unit_dir.mkdir(parents=True, exist_ok=True)
        for name in drift:
            _replace_file(unit_dir / name, rendered[name])
    _systemctl("daemon-reload")
    _verify_loaded(unit_dir, rendered)
    _systemctl("enable", "--no-reload", "--now", TIMER)
    try:
        next_elapse = _next_elapse()
    except ValueError as error:
        try:
            _systemctl("disable", "--now", TIMER)
        except ReleaseError as stop_error:
            raise ReleaseError(f"{error}. {stop_error}") from None
        raise
    return "installed" if drift else "unchanged", next_elapse


def require_vector_comparison(binding, result=Path()):
    """Refuse a new embedding image until a result names both digests."""
    scope = ("--kubeconfig", binding["kubeconfig"], "--namespace", NAMESPACE)
    args = ("deployment", "filtered-embedding", "-o", "json")
    live = strict_json(_run("kubectl", scope, "get", args, timeout=20))
    [container] = live["spec"]["template"]["spec"]["containers"]
    new = container["image"].rpartition("@")[2]
    # The embedding image whose vectors match those in the catalog index.
    record = Path(binding["root"]) / "compared-embedding-digest"
    old = record.read_text().strip() if record.exists() else ""
    _require(old, f"first record the embedding image of the index in {record}")
    if old == new:
        return
    text = result.read_text() if result.is_file() else ""
    _require(
        old in text and new in text,
        f"the timer stays off until a comparison result names {old} and {new}",
    )
    _replace_file(record, new.encode())
