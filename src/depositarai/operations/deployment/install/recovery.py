"""Check model access and recover the last usable Helm release."""

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from depositarai.operations.deployment.refresh.record import (
    API,
    SLOT,
    first_state,
)
from depositarai.operations.deployment.release import settings
from depositarai.operations.deployment.release.commands import (
    CLIENT_SIDE,
    _require,
    _run,
)
from depositarai.operations.deployment.release.slot import stored_slot

from . import inputs, models, network
from .namespace import NAMESPACE, RELEASE, SCOPE, _get, _helm


def _preflight(
    folder: Path,
    roles: Mapping[str, Mapping[str, Any]],
    keys: Mapping[str, str],
    last: Sequence[Mapping[str, Any]],
    has_refresh_journal: bool,
    probe_rows: Callable[[], Sequence[Mapping[str, Any]]],
):
    """Test the keys before changing the site, even during recovery."""
    deployed, rollback = _recovery(last, has_refresh_journal)
    installed = {}
    if deployed:
        target = ("--revision", rollback) if rollback else ()
        installed = _helm("get", "values", RELEASE, *target, "--all")
    versions = inputs.service_keys(folder, keys)
    _check_models(roles, keys, versions, installed, probe_rows)
    if rollback:
        words = (RELEASE, rollback, CLIENT_SIDE)
        _run("helm", SCOPE, "rollback", words, timeout=300)
    return installed, versions


def _check_models_here(folder: Path, rows: Sequence[Mapping[str, Any]]):
    """Look for the files and the cards before the first long step."""
    missing = models.missing_files(folder, rows)
    _require(not missing, missing)
    nodes = _get("nodes")["items"]
    here = Path("/etc/machine-id").read_text().strip()
    _require(
        [row["status"]["nodeInfo"]["machineID"] for row in nodes] == [here],
        "the cluster must be this one machine, where the files are",
    )
    models.check_cards(rows, _get, nodes[0]["status"])
    return nodes[0]["metadata"]["name"]


def _check_models(
    roles: Mapping[str, Mapping[str, Any]],
    keys: Mapping[str, str],
    versions: Mapping[str, Any],
    installed: Mapping[str, Any],
    probe_rows: Callable[[], Sequence[Mapping[str, Any]]],
):
    """Ask only the changed services, so a renewal can run during an outage."""
    previous = installed.get("inputs", {}).get("serviceKeys", {})
    changed = {
        name
        for name in keys
        if name not in versions
        or versions[name]["metadata"]["name"] != previous.get(name)
    }
    if not roles.get("answer"):
        return
    before = models.active(installed.get("models", {}))
    selected = {
        role
        for role, model in roles.items()
        if models.is_tested(role, model)
        and (
            _asked(role, roles) != _asked(role, before)
            or model.get("keySecret") in changed
        )
    }
    if selected:
        with network.probe(SCOPE, probe_rows()) as pod:
            models.check(roles, keys, pod, selected)


def _asked(role: str, roles: Mapping[str, Mapping[str, Any]]):
    """Return what decides about the test. A new setting starts empty."""
    model = roles.get(role) or {}
    given = {name: value for name, value in model.items() if value}
    return given, models.all_roles(role, roles)


def _recovery(last: Sequence[Mapping[str, Any]], has_refresh_journal: bool):
    """Find a good release and any rollback to do after the model tests."""
    api = _get("service", API)
    slot = api and api["spec"].get("selector", {}).get(SLOT)
    if not has_refresh_journal and api:
        # The installer has yet to read the catalog. Check the route now.
        first_state({"slot": slot}, api)
    if last and last[0]["status"] == "deployed":
        return True, ""
    history = _helm("history", RELEASE) if last else []
    good = [
        int(row["revision"])
        for row in history
        if row["status"] in ("deployed", "superseded")
    ]
    if not good:
        _require(
            not has_refresh_journal,
            "no good Helm revision for the refreshed site",
        )
        return False, ""

    revision = str(max(good))
    if has_refresh_journal:
        target = _helm("get", "values", RELEASE, "--revision", revision)
        if slot != stored_slot(target):
            # A release first tells Helm the slot of the last refresh. If that
            # broke off, the next release goes on with it.
            return True, ""
    return True, revision


def _replace_programs(folder: Path, has_refresh_journal: bool):
    """Check the certificate of the index after any rollback."""
    # Kubernetes never replaces the index while nobody trusts it.
    ca, ended = _index_certificate()
    if has_refresh_journal:
        _require(not ended, "the certificate of the index has ended")
        return False
    return ended or ca != (folder / "private" / inputs.INDEX_CA).read_bytes()


def _index_certificate():
    """Return the CA of the index, and whether its certificate has ended."""
    name = _helm("get", "values", RELEASE)["inputs"]["catalogTLS"]
    files = [Path(path).name for path in inputs.SECRETS["catalogTLS"][:2]]
    ca, node = (settings.secret_key(NAMESPACE, name, key) for key in files)
    return ca, inputs.ends(node)
