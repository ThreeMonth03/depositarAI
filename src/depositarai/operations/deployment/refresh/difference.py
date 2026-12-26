"""Show or accept a large change or the retirement of an older catalog.

A limit stops the nightly refresh or the hourly check when much has changed at
the source. The program that stopped writes down each dataset and its new
state. An operator can accept exactly this. What changes later counts toward
the limits again.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from depositarai import eligibility, private_io
from depositarai.operations import refresh_policy, withdrawals
from depositarai.operations.metadata_sync import ckan, transport, visibility
from depositarai.operations.shared.digests import canonical_json_sha256
from depositarai.serialization import strict_json

if TYPE_CHECKING:
    from depositarai.catalog.bundle import CatalogBundle

    from .run import Cluster

FILE = "differences.json"
RETIREMENT = "k3s-refresh-retirement"
RECIPE_CHANGED = "refresh_recipe_changed"
# Two differences with 10,000 datasets each and one catalog pair.
MAX_BYTES = 4 * 1024**2
# Long enough for the next night, whenever somebody accepts.
LASTS = timedelta(hours=30)
_LOGGER = logging.getLogger(__name__)


def _digest(states: Mapping[str, str | None]):
    return canonical_json_sha256(states)[:12]


def _time(later: timedelta = timedelta()):
    now = datetime.now(timezone.utc) + later
    return now.isoformat(timespec="seconds")


def _validate_approval(program: str, entry: Mapping[str, Any]):
    until = entry["accepted_until"]
    if until is not None:
        date = datetime.fromisoformat(until)
        if (
            date.tzinfo != timezone.utc
            or date.isoformat(timespec="seconds") != until
        ):
            raise ValueError("expected a UTC approval deadline")
    states = entry["states"]
    if program == RETIREMENT:
        if (
            entry["reason"] != RECIPE_CHANGED
            or set(states) != {"previous", "active", "revision"}
            or not re.fullmatch("[0-9a-f]{40}", states["revision"])
            or not all(
                re.fullmatch("[0-9a-f]{64}", states[key])
                for key in ("previous", "active")
            )
        ):
            raise ValueError("expected two manifests and a revision")
        return
    for state in states.values():
        if state is not None and not re.fullmatch("[0-9a-f]{64}", state):
            raise ValueError("expected a state digest or a missing dataset")


def _read(fd: int):
    """Read the differences. A file that can't be read accepts nothing.

    An approval is optional, but the hourly check must go on without it. Only
    the check takes a dataset that became private out of the search.
    """
    try:
        found = strict_json(
            private_io.read_file(fd, FILE, mode=0o600, max_bytes=MAX_BYTES)
        )
        for item in found.items():
            _validate_approval(*item)
            _report(*item)  # This needs every field.
    except FileNotFoundError:
        return {}
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        RecursionError,
    ) as error:
        _LOGGER.warning(
            "differences_unreadable, so nothing is accepted: %s: %s",
            type(error).__name__,
            error,
        )
        return {}
    return found


@contextmanager
def _differences(root: Path | str, *, write: bool = False):
    """Give the last difference of each program. The caller has the lock."""
    fd = private_io.open_directory(Path(root))
    try:
        found = _read(fd)
        yield found
        if write:
            private_io.write_json(
                fd, FILE, found, replace=True, max_bytes=MAX_BYTES
            )
    finally:
        os.close(fd)


def accepted(root: Path | str):
    """Return the accepted datasets, each with its state."""
    with _differences(root) as found:
        return {
            pair
            for program, entry in found.items()
            if program != RETIREMENT
            and (entry["accepted_until"] or "") > _time()
            for pair in entry["states"].items()
        }


def stop(
    root: Path | str,
    program: str,
    reason: str,
    states: Mapping[str, str | None],
    titles: Mapping[str, str],
):
    """Write down what stopped a program, and return the name to accept it by.

    :param states: The new digest of each changed dataset, and None for each
        one that is missing.
    """
    examples = {key: titles[key] for key in sorted(states)[:5]}
    with _differences(root, write=True) as found:
        found[program] = _entry(reason, states, examples)
    return _digest(states)


def _entry(
    reason: str, states: Mapping[str, str | None], examples: Mapping[str, Any]
):
    return {
        "reason": reason,
        "found_at": _time(),
        "states": states,
        "examples": examples,
        "accepted_until": None,
    }


def review_retirement(
    root: Path | str,
    previous: Mapping[str, Any],
    active: Mapping[str, Any],
    old_recipe: int | None,
    active_recipe: int | None,
):
    """Ask about this ordered pair, independently of source changes."""
    states = {
        "previous": previous["manifest"],
        "active": active["manifest"],
        "revision": active["revision"],
    }
    with _differences(root) as found:
        entry = found.get(RETIREMENT)
        if (
            entry
            and entry["states"] == states
            and (entry["accepted_until"] or "") > _time()
        ):
            return None
    catalogs = {
        key: {
            "slot": row["slot"],
            "catalog_day": row.get("catalog_day"),
            "recipe": recipe,
            "manifest": row["manifest"],
        }
        for key, row, recipe in (
            ("previous", previous, old_recipe),
            ("active", active, active_recipe),
        )
    }
    with _differences(root, write=True) as found:
        found[RETIREMENT] = _entry(RECIPE_CHANGED, states, catalogs)
    return {
        "status": "paused",
        "reason": RECIPE_CHANGED,
        "difference": _digest(states),
        "catalogs": catalogs,
    }


def confirmed_gone(cluster: Cluster, spec: Mapping[str, Any]):
    """Return what the hourly check found private or deleted at the source."""
    [volume] = [
        item
        for item in spec["template"]["spec"]["volumes"]
        if item["name"] == "eligibility"
    ]
    listed = cluster.get("configmap", volume["configMap"]["name"])
    withdrawn = eligibility.parse(
        listed["data"][eligibility.FILE_NAME].encode("ascii")
    )
    return {
        key
        for key, entry in withdrawn.datasets.items()
        if entry["evidence"] in visibility.GONE
    }


def _confirmed_missing(missing: set[str], deadline: float):
    """Apply the hourly check's rule to new absences in two short scans."""
    if len(missing) > withdrawals.MAX_CONFIRMATIONS:
        return False
    pace = transport.Pace()
    pace.wait_from_now()
    for key in sorted(missing):
        answer = pace.fetch(visibility.dataset_state, key, deadline=deadline)
        if answer in visibility.GONE:
            continue
        # A public record may have left a filtered catalog.
        if (
            answer == visibility.PUBLIC
            and ckan.SITE.filter
            and pace.fetch(ckan.outside_filter, key, deadline=deadline)
        ):
            continue
        return False
    return True


def review(
    cluster: Cluster,
    config: Mapping[str, Any],
    spec: Mapping[str, Any],
    diff: Mapping[str, Any],
    before: CatalogBundle,
    checks: Sequence[Mapping[str, Any]],
):
    """Compare what changed at the source with the limits."""
    root = config["root"]
    states = dict.fromkeys(diff["missing"]) | {
        item["dataset_id"]: item["after_state"] for item in diff["changed"]
    }
    waived = frozenset(key for key, _ in states.items() & accepted(root))
    missing = set(diff["missing"])
    gone = confirmed_gone(cluster, spec) & missing if missing else set()
    waived |= gone
    status, reason, counts = refresh_policy.review(
        diff,
        refresh_policy.DEFAULT_MAX_MISSING,
        refresh_policy.DEFAULT_MAX_CHANGED,
        waived=waived,
    )
    # Approval waives a size limit. Only the source can confirm an absence.
    unconfirmed = missing - gone
    if (
        status == "changed"
        and unconfirmed
        and len(checks) == 2
        and all(check["max_delta"] > 0 for check in checks)
        and not _confirmed_missing(unconfirmed, cluster.deadline)
    ):
        status, reason = "paused", "refresh_unconfirmed_missing"
    result = {"status": status, "reason": reason, "diff": counts}
    if reason in refresh_policy.ACCEPTABLE:
        titles = {row["dataset_id"]: row["title"] for row in before.documents}
        result["difference"] = stop(
            root, "k3s-refresh", reason, states, titles
        )
    return result


def _report(program: str, entry: Mapping[str, Any]):
    report = {
        "program": program,
        "difference": _digest(entry["states"]),
        "reason": entry["reason"],
        "found_at": entry["found_at"],
        "accepted_until": entry["accepted_until"],
    }
    if program == RETIREMENT:
        return {
            **report,
            "catalogs": entry["examples"],
            "revision": entry["states"]["revision"],
        }
    missing = list(entry["states"].values()).count(None)
    return {
        **report,
        "missing": missing,
        "changed": len(entry["states"]) - missing,
        "examples": entry["examples"],
    }


def run(config: Mapping[str, Any], accept: str | None = None):
    """Show the last differences, or accept the one with this digest."""
    root = Path(config["root"])
    with (
        private_io.locked_directory(root),
        _differences(root, write=accept is not None) as found,
    ):
        chosen = {
            program: entry
            for program, entry in found.items()
            if accept in (None, _digest(entry["states"]))
        }
        if accept is not None:
            for entry in chosen.values():
                entry["accepted_until"] = _time(LASTS)
        status = "shown" if accept is None else "accepted"
        return {
            "status": status if chosen or accept is None else "unknown",
            "differences": [_report(*item) for item in chosen.items()],
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument(
        "--accept",
        metavar="DIFFERENCE",
        help="let the next runs go on with this difference",
    )
    args = parser.parse_args()
    try:
        report = run(strict_json(args.config.read_bytes()), args.accept)
    except BlockingIOError:
        report = {"status": "skipped", "reason": "refresh_lock_busy"}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(report["status"] in {"skipped", "unknown"})
