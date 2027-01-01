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
import re
import sys
from collections.abc import Callable, Mapping, Set
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from depositarai import eligibility, private_io
from depositarai.operations import refresh_policy, withdrawals
from depositarai.operations.metadata_sync import ckan, transport, visibility
from depositarai.operations.shared.digests import canonical_json_sha256
from depositarai.serialization import strict_json

from . import withdrawal_status
from .cluster import Cluster, withdrawal_list
from .file_problems import READ_ERRORS

if TYPE_CHECKING:
    from depositarai.catalog.bundle import CatalogBundle

FILE = "differences.json"
# Approval to delete the previous slot lasts 30 hours for this catalog pair.
RETIREMENT = "k3s-refresh-retirement"
# The rules used to build the two catalogs differ or are unknown.
RECIPE_CHANGED = "refresh_recipe_changed"
# Two differences with 10,000 datasets each and one catalog pair.
MAX_BYTES = 4 * 1024**2
# Long enough for the next night, whenever somebody accepts.
LASTS = timedelta(hours=30)
UNREADABLE = """\
Check the path of refresh-settings.json, the folder that it names as root, and
your rights to both. If differences.json in this folder is damaged, delete it.
The next run that needs approval writes it again."""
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
    """Read the differences, and refuse a file with a mistake."""
    try:
        raw = private_io.read_file(fd, FILE, mode=0o600, max_bytes=MAX_BYTES)
    except FileNotFoundError:
        return {}
    found = strict_json(raw)
    for item in found.items():
        _validate_approval(*item)
        _report(*item)  # This needs every field.
    return found


def _read_or_nothing(fd: int):
    """Read the differences. A file that can't be read accepts nothing.

    An approval is optional, but the hourly check must go on without it.
    """
    try:
        return _read(fd)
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


@contextmanager
def _differences(
    root: Path | str,
    *,
    write: bool = False,
    read: Callable[[int], dict[str, Any]] = _read_or_nothing,
):
    """Give the last difference of each program. The caller has the lock."""
    with private_io.opened_directory(Path(root)) as fd:
        found = read(fd)
        yield found
        if write:
            private_io.write_json(
                fd, FILE, found, replace=True, max_bytes=MAX_BYTES
            )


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


def _listed(cluster: Cluster, spec: Mapping[str, Any]):
    configmap = cluster.get("configmap", withdrawal_list(spec))
    listed, _ = withdrawal_status.read_list(configmap["data"])
    return configmap, listed


def _confirmed_missing(
    missing: set[str], deadline: float, approved: frozenset[str]
):
    """Check unapproved absences first and collect definite withdrawals."""
    pending = missing - approved
    ordered = sorted(pending) + sorted(missing & approved)
    confirmed = {}
    complete = len(pending) <= withdrawals.MAX_CONFIRMATIONS
    pace = transport.Pace()
    pace.wait_from_now()
    for key in ordered[: withdrawals.MAX_CONFIRMATIONS]:
        answer = pace.fetch(visibility.dataset_state, key, deadline=deadline)
        if answer in visibility.GONE:
            confirmed[key] = answer
            continue
        if key in approved:
            continue
        # A public record may have left a filtered catalog.
        if (
            answer == visibility.PUBLIC
            and ckan.SITE.filter
            and pace.fetch(ckan.outside_filter, key, deadline=deadline)
        ):
            continue
        complete = False
    return confirmed, complete


def review(
    cluster: Cluster,
    config: Mapping[str, Any],
    spec: Mapping[str, Any],
    diff: Mapping[str, Any],
    before: CatalogBundle,
    *,
    skipped: Set[str] = frozenset(),
):
    """Compare what changed at the source with the limits."""
    root = config["root"]
    states = dict.fromkeys(diff["missing"]) | {
        item["dataset_id"]: item["after_state"] for item in diff["changed"]
    }
    approved = frozenset(key for key, _ in states.items() & accepted(root))
    missing = set(diff["missing"])
    configmap, listed = (
        _listed(cluster, spec) if missing else ({}, eligibility.EMPTY)
    )
    gone = {
        key
        for key in missing & listed.ids
        if listed.datasets[key]["evidence"] in visibility.GONE
    }
    status, reason, counts = refresh_policy.review(
        diff,
        refresh_policy.DEFAULT_MAX_MISSING,
        refresh_policy.DEFAULT_MAX_CHANGED,
        waived=approved | gone,
    )
    # Both scans saw the skipped records at the source, so they aren't gone.
    # They still count toward the limit above.
    unconfirmed = missing - gone - skipped
    if status == "changed" and unconfirmed:
        confirmed, complete = _confirmed_missing(
            unconfirmed, cluster.deadline, approved
        )
        if confirmed:
            # The hourly check also reads this module for approvals.
            from . import visibility as watchdog

            watchdog.publish_missing(
                cluster, root, configmap, listed, confirmed
            )
        if not complete:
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
        _differences(root, write=accept is not None, read=_read) as found,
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
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Look at the change first, and then accept its difference:\n\n"
            "%(prog)s refresh-settings.json\n"
            "%(prog)s refresh-settings.json --accept 3f9a1c20b7de"
        ),
    )
    parser.add_argument("config", type=Path, help="refresh-settings.json")
    parser.add_argument(
        "--accept",
        metavar="DIFFERENCE",
        help=(
            f"let the runs of the next {LASTS // timedelta(hours=1)} hours "
            "go on with this difference. No command takes this back. With "
            f"{RETIREMENT}, you lose the way back: the next refresh can "
            "delete the previous catalog, even if its new index then fails"
        ),
    )
    args = parser.parse_args()
    try:
        report = run(strict_json(args.config.read_bytes()), args.accept)
    except BlockingIOError:
        report = {"status": "skipped", "reason": "refresh_lock_busy"}
    except READ_ERRORS:
        print(UNREADABLE, file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(report["status"] in {"skipped", "unknown"})
