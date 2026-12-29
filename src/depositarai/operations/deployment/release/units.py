"""Reconcile the refresh account's systemd units with the release checkout."""

import json
import os
import re
import shlex
from collections.abc import Mapping, Sequence
from configparser import ConfigParser, Error
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from depositarai.catalog import embedding
from depositarai.operations.deployment.opensearch_tls import read_bounded
from depositarai.operations.deployment.refresh.record import (
    COMPARED,
    FALLBACK_NAMESPACE,
    MAX_BYTES,
    START,
    as_owner,
    start_on,
)
from depositarai.operations.deployment.refresh.timing import start_time
from depositarai.operations.deployment.release.commands import (
    ReleaseError,
    _require,
    _run,
)
from depositarai.serialization import strict_json

# The examples reserve CPUs 30–31 for refresh and 12–15 for withdrawals.
# On smaller hosts omit both CPU lists so systemd can start the jobs.
MIN_CPUS_FOR_AFFINITY = 32
SERVICE = "depositarai-k3s-refresh.service"
TIMER = "depositarai-k3s-refresh.timer"
VISIBILITY = "depositarai-k3s-visibility.service"
FIND_FACTS = "depositarai-k3s-find-facts.service"
SERVICES = (SERVICE, VISIBILITY, FIND_FACTS)
# What evaluation.vectors writes after a pass. The release runs without
# Pydantic, so it checks the form itself.
_SERVER = {"version": [str], "model_digest": [str], "image_digest": [str]}
_RESULT = {
    "old": [dict],
    "new": [dict],
    "max_difference": [int, float],
    "text": [str],
    "alone": [bool],
    "min_cosine": [int, float],
}
PATH_SETTINGS = ("root", "kubeconfig", "api_key", "admin_password", "ca")
_SYSTEMD = "org.freedesktop.systemd1"
UNIT_FIELDS = {
    "service": (
        "Service",
        ("TimeoutStartSec", "WorkingDirectory", "ExecStart"),
    ),
    "timer": ("Timer", ("OnCalendar",)),
}
# Only find-facts has these. systemctl has no line for a missing command.
OPTIONAL_FIELDS = ("TimeoutStopSec", "ExecStopPost")


def _path_value(path: Path):
    value = str(path)
    _require(
        path.is_absolute() and not re.search(r"[\x00-\x1f\x7f]", value),
        "invalid refresh unit path",
    )
    return value.replace("%", "%%")


def _exec_path(path: Path):
    return json.dumps(_path_value(path).replace("$", "$$"), ensure_ascii=False)


def _timer(service: str):
    return service.replace(".service", ".timer")


def _count_from(start: time, unit: str):
    """Move each hour of an example, which fits the usual start."""
    later = start.hour - START.hour
    # The hourly timer has *:05:00 UTC, which stays.
    return re.sub(
        r"(?<![:\d])\d\d(?=:\d\d(:00)? UTC)",
        lambda hour: str(int(hour[0]) + later).zfill(2),
        unit,
    )


def render_units(checkout: Path, python: Path, config: Path, start: time):
    """Render the repository units while retaining their other directives."""
    source = checkout / "deploy/systemd"
    directory = _path_value(checkout)
    _require(
        directory.rstrip() == directory and not directory.endswith("\\"),
        "invalid refresh working directory",
    )
    values = {
        "/absolute/pinned/operator-source/scripts/depositarai.py": _exec_path(
            checkout / "scripts/depositarai.py"
        ),
        "/absolute/pinned/operator-source": directory,
        "/usr/bin/python3.13": _exec_path(python),
        "/absolute/private/k3s-refresh.json": _exec_path(config),
    }
    pattern = "|".join(map(re.escape, values))
    units = {}
    for name in SERVICES:
        template = (source / f"{name}.example").read_bytes().decode("utf-8")
        if (os.cpu_count() or 1) < MIN_CPUS_FOR_AFFINITY:
            template = re.sub(r"CPUAffinity=.*\n", "", template)
        _require(
            all(placeholder in template for placeholder in values),
            f"{name} template placeholders",
        )
        template = _count_from(start, template)
        service = re.sub(pattern, lambda match: values[match[0]], template)
        units[name] = service.encode()
        timer = (source / _timer(name)).read_text("utf-8")
        units[_timer(name)] = _count_from(start, timer).encode()
    return units


def _properties(name: str, data: bytes):
    section, fields = UNIT_FIELDS[name.rpartition(".")[2]]
    unit = ConfigParser(interpolation=None, strict=False)
    try:
        unit.read_string(data.decode("utf-8"))
    except (Error, UnicodeError):
        return {}
    values = {field: unit.get(section, field, fallback="") for field in fields}
    for field in OPTIONAL_FIELDS:
        if unit.has_option(section, field):
            values[field] = unit.get(section, field)
    return values


def installed_refresh(
    service: str = SERVICE, *, directory: Path | None = None
):
    """Return the Python and the settings file of the installed service."""
    path = (directory or user_unit_directory()) / service
    _require(path.is_file(), f"{service} is not installed")
    unit = _properties(service, read_bounded(path, MAX_BYTES))
    command = unit["ExecStart"].replace("%%", "%").replace("$$", "$")
    python, *_, config, _ = shlex.split(command)
    return Path(python), Path(config)


def refresh_settings(config: Path, *, bounded: bool):
    try:
        raw = (
            read_bounded(config, MAX_BYTES) if bounded else config.read_bytes()
        )
    except FileNotFoundError:
        raise ReleaseError(
            "the refresh settings file is missing. Check REFRESH_CONFIG "
            "and the path in the installed refresh service"
        ) from None
    return strict_json(raw)


def check_refresh_units(refresh_root: str):
    """Refuse a running refresh, and name the units that will change."""
    with as_owner(refresh_root):
        python, config = installed_refresh()
        settings = refresh_settings(config, bounded=True)
        require_absolute_paths(settings)
        _require(
            Path(settings["root"]) == Path(refresh_root),
            "Pass the refresh root in the installed settings "
            "as the third argument to release.",
        )
        require_stopped_refresh()
        drift = unit_drift(
            user_unit_directory(),
            render_units(Path.cwd(), python, config, start_time(settings)),
        )
    print(json.dumps({"refresh_unit_drift": drift}))


def require_absolute_paths(settings: Mapping[str, Any]):
    """Refuse a path that depends on the folder in which the units start."""
    seed = settings["seed"]
    paths = {name: settings.get(name, "/") for name in PATH_SETTINGS}
    # The first catalog bundle stays available across nightly switches.
    paths["seed.bundle_path"] = {**seed}.get("bundle_path", "/")
    relative = [
        name for name, path in paths.items() if not str(path).startswith("/")
    ]
    _require(
        not relative,
        f"the refresh settings need an absolute path: {', '.join(relative)}",
    )


def unit_drift(unit_dir: Path, rendered: Mapping[str, bytes]):
    """Return drift by unit, including edits outside the release directives."""
    drift = {}
    for name, desired in rendered.items():
        try:
            installed = read_bounded(unit_dir / name, MAX_BYTES)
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


def _replace_file(path: Path, data: bytes):
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def _systemd(
    tool: str, scope: Sequence[str], action: str, args: Sequence[str]
):
    return _run(
        tool,
        scope,
        action,
        args,
        timeout=20,
        env_extra={
            "XDG_RUNTIME_DIR": os.environ.get("XDG_RUNTIME_DIR")
            or f"/run/user/{os.geteuid()}",
            "LC_ALL": "C",
        },
    )


def _systemctl(action: str, *args: str):
    return _systemd("systemctl", ("--user", "--timestamp=utc"), action, args)


def _show(name: str, *fields: str):
    raw = _systemctl("show", "--property=" + ",".join(fields), name)
    return _properties_from_manager(raw, name, fields)


def _properties_from_manager(raw: bytes, name: str, fields: Sequence[str]):
    lines = raw.decode().splitlines()
    properties = dict(line.split("=", 1) for line in lines if "=" in line)
    _require(
        len(properties) == len(lines) and properties.keys() == set(fields),
        f"{name} {', '.join(fields)} read-back mismatch",
    )
    return properties


def timer_state(account: str | None, timer: str = TIMER):
    """Read a timer's state and next start from the account's manager."""
    scope = ("--user", "--timestamp=utc")
    if account:
        scope += (f"--machine={account}@.host",)
    fields = ("ActiveState", "NextElapseUSecRealtime")
    raw = _run(
        "systemctl",
        scope,
        "show",
        ("--property=" + ",".join(fields), timer),
        timeout=20,
        log_stderr=False,
        env_extra={"LC_ALL": "C"},
    )
    properties = _properties_from_manager(raw, timer, fields)
    state = properties["ActiveState"]
    if state == "inactive":
        return "off", None
    _require(state == "active", "timer state")
    start = datetime.strptime(
        properties["NextElapseUSecRealtime"], "%a %Y-%m-%d %H:%M:%S UTC"
    ).replace(tzinfo=timezone.utc)
    return "on", start.isoformat()


def is_on():
    """Tell whether one of the timers can still start its program."""
    for name in map(_timer, SERVICES):
        live = _show(name, "UnitFileState", "ActiveState")
        enabled = live["UnitFileState"].startswith("enabled")
        if enabled or live["ActiveState"] in {"active", "activating"}:
            return True
    return False


def switch_timers(action: str):
    """Enable or disable the nightly programs and the hourly check."""
    for timer in map(_timer, SERVICES):
        # A site from an older version doesn't have all of them yet.
        if (user_unit_directory() / timer).exists():
            _systemctl(action, "--now", timer)


def require_stopped_refresh():
    """Refuse a release while a program changes files or models at night.

    The timer of find-facts can stay on. The release holds the lock of the
    refresh now, and without this lock the program ends before it begins.
    """
    refresh = f"disable --now {TIMER}, and wait until {SERVICE} ends"
    ways = {SERVICE: refresh, TIMER: refresh, FIND_FACTS: f"stop {FIND_FACTS}"}
    for name, way in ways.items():
        live = _show(name, "ActiveState", "UnitFileState")
        _require(
            live["ActiveState"] in {"inactive", "failed"}
            and not live["UnitFileState"].startswith("enabled"),
            f"run systemctl --user {way}",
        )


def _loaded(name: str, unit_dir: Path, *fields: str):
    live = _show(name, "FragmentPath", "DropInPaths", *fields)
    _require(
        live["FragmentPath"] == str(unit_dir / name),
        f"{name} FragmentPath mismatch",
    )
    _require(not live["DropInPaths"], f"{name} DropInPaths must be empty")
    return live


def _exec_matches(name: str, field: str, argv: list[str]):
    # systemctl flattens argv[]. The structured property preserves paths with
    # spaces as single arguments.
    unit = name.replace("-", "_2d").replace(".", "_2e")
    args = (
        _SYSTEMD,
        f"/org/freedesktop/systemd1/unit/{unit}",
        _SYSTEMD + ".Service",
        field,
    )
    raw = _systemd("busctl", ("--user", "--json=short"), "get-property", args)
    rows = strict_json(raw)["data"]
    return len(rows) == 1 and rows[0][:3] == [argv[0], argv, False]


def _verify_loaded(unit_dir: Path, rendered: Mapping[str, bytes], name: str):
    expected = _properties(name, rendered[name])
    commands = [key for key in expected if key.startswith("Exec")]
    limits = {
        key.replace("Sec", "USec"): value
        for key, value in expected.items()
        if key.startswith("Timeout")
    }
    service = _loaded(name, unit_dir, "WorkingDirectory", *commands, *limits)
    for field in commands:
        argv = shlex.split(expected[field].replace("%%", "%"))
        command = f"{{ path={argv[0]} ; argv[]={' '.join(argv)} ; "
        _require(
            service[field].startswith(command)
            and _exec_matches(name, field, argv),
            f"{name} {field} mismatch",
        )
    _require(
        service["WorkingDirectory"]
        == expected["WorkingDirectory"].replace("%%", "%"),
        f"{name} WorkingDirectory mismatch",
    )
    for field, limit in limits.items():
        timing = _systemd("systemd-analyze", (), "timespan", (limit,))
        _require(
            timing.decode().splitlines()[-1].strip()
            == f"Human: {service[field]}",
            f"{name} {field} mismatch",
        )
    name = _timer(name)
    timer = _loaded(name, unit_dir, "TimersCalendar")
    calendar = _properties(name, rendered[name])["OnCalendar"]
    _require(
        re.fullmatch(
            r"\{ OnCalendar="
            + re.escape(calendar)
            + r" ; next_elapse=[^{}]+ \}",
            timer["TimersCalendar"],
        ),
        f"{name} TimersCalendar mismatch",
    )


def _next_elapse(start: time):
    now = datetime.now(timezone.utc)
    expected = start_on(now, start)
    if expected <= now:
        expected += timedelta(days=1)
    next_elapse = _show(TIMER, "NextElapseUSecRealtime")[
        "NextElapseUSecRealtime"
    ]
    _require(
        next_elapse == expected.strftime("%a %Y-%m-%d %H:%M:%S UTC"),
        f"{TIMER} NextElapseUSecRealtime is not the next {start:%H:%M} UTC",
    )
    return next_elapse


def install_units(unit_dir: Path, rendered: Mapping[str, bytes], start: time):
    """Check the manager, publish changes and verify the effective schedule.

    This always starts the refresh timer. The timers that an operator has
    enabled pause during the change. After a failure they stay off, and the
    next try starts them.
    """
    drift = unit_drift(unit_dir, rendered)
    _systemctl("show-environment")
    enabled = [
        timer
        for timer in map(_timer, SERVICES)
        if _show(timer, "UnitFileState")["UnitFileState"] == "enabled"
    ]
    if enabled:
        # After a mere stop, systemd still counts from the last run. If the new
        # time has passed since then, the program would start at once.
        _systemctl("disable", "--now", *enabled)
    try:
        if drift:
            unit_dir.mkdir(parents=True, exist_ok=True)
            for name in drift:
                _replace_file(unit_dir / name, rendered[name])
        _systemctl("daemon-reload")
        for service in SERVICES:
            _verify_loaded(unit_dir, rendered, service)
    finally:
        if enabled:
            _systemctl("enable", *enabled)
    if enabled:
        _systemctl("start", *enabled)
    _systemctl("enable", "--no-reload", "--now", TIMER)
    try:
        next_elapse = _next_elapse(start)
    except ValueError as error:
        try:
            _systemctl("disable", "--now", TIMER)
        except ReleaseError as stop_error:
            raise ReleaseError(f"{error}. {stop_error}") from None
        raise
    return "installed" if drift else "unchanged", next_elapse


def _has_form(value: Any, form: Mapping[str, Sequence[type]]):
    return (
        type(value) is dict
        and value.keys() == form.keys()
        and all(type(value[key]) in kinds for key, kinds in form.items())
    )


def _same_vectors(result: Path, images: set[str], model: str):
    """Tell whether the file is a passed comparison of these two images."""
    try:
        report = strict_json(result.read_bytes())
    except (OSError, ValueError):
        return False
    if not _has_form(report, _RESULT):
        return False
    sides = (report["old"], report["new"])
    # Going back compares the same images in the other order.
    return (
        all(_has_form(side, _SERVER) for side in sides)
        and {side["image_digest"] for side in sides} == images
        and {side["model_digest"] for side in sides} == {model}
        and 0 <= report["max_difference"] <= embedding.MAX_DIFFERENCE
    )


def confirm_embedding_image(binding: Mapping[str, Any], result: Path = Path()):
    """Record a new embedding image if its vectors are the same.

    :param binding: the settings of the refresh.
    :param result: the file that evaluation.vectors writes after a pass.
    :raises ReleaseError: if the index has the vectors of another image, and
        the result isn't a passed comparison of these two.
    """
    namespace = (
        binding["environment"]["SITE_NAMESPACE"]
        if "environment" in binding
        else FALLBACK_NAMESPACE
    )
    scope = ("--kubeconfig", binding["kubeconfig"], "--namespace", namespace)
    args = ("deployment", "filtered-embedding", "-o", "json")
    live = strict_json(_run("kubectl", scope, "get", args, timeout=20))
    [container] = live["spec"]["template"]["spec"]["containers"]
    new = container["image"].rpartition("@")[2]
    record = Path(binding["root"]) / COMPARED
    old = record.read_text().strip() if record.exists() else ""
    _require(old, f"first record the embedding image of the index in {record}")
    if old == new:
        return
    model = embedding.catalog_manifest(binding.get("embedding", {}))
    _require(
        _same_vectors(result, {old, new}, model),
        "the timer stays off until you give the result of a passed "
        f"comparison of {old} and {new} with the model {model}",
    )
    _replace_file(record, new.encode())
