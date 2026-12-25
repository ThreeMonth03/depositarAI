"""Plan changes to the list of datasets withdrawn from search results.

The visibility check publishes the list and the conversation API applies it on
every request (see ``depositarai.eligibility``).

Automatic entries come from a definite upstream answer (404 or 403) and
leave only after the dataset is seen public again; an older catalog never
restores them. A check asks only about datasets in the current catalog, so
the number of requests doesn't grow with the list. A dataset that is public
again returns with the next nightly catalog, and the check after that
restores it. Manual entries, such as takedown requests, leave only through
an explicit restore.
"""

from __future__ import annotations

import hashlib
import math
import time

from depositarai import eligibility
from depositarai.operations.metadata_sync import source, visibility
from depositarai.serialization import canonical_json

# Room for every confirmation and the pause before it. The hourly check that
# starts 25 minutes before the refresh still ends before it.
CHECK_SECONDS = 1200
# Confirmation requests per check, shared by new and restoring datasets.
MAX_CONFIRMATIONS = 100
# More missing names than this looks like an upstream fault, not
# withdrawals, so the check changes nothing.
ANOMALY_MINIMUM = 20
ANOMALY_FRACTION = 0.02


class WithdrawalError(ValueError):
    """``args[0]`` is a fixed ``withdrawal_*`` code, safe to report."""


class MissingLimitError(WithdrawalError):
    """Too many datasets are missing at once, and nobody accepted that."""

    def __init__(self, datasets):
        super().__init__("withdrawal_missing_limit")
        self.datasets = datasets


def observed_at(now):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))


def validate_dataset_id(dataset_id):
    if (
        type(dataset_id) is not str
        or eligibility.DATASET_ID.fullmatch(dataset_id) is None
    ):
        raise WithdrawalError("withdrawal_dataset_invalid")


def manual_withdrawal(previous, dataset_id, *, now):
    entry = previous.datasets.get(dataset_id)
    if entry is not None and entry["evidence"] == "manual":
        raise WithdrawalError("withdrawal_already_manual")
    datasets = dict(previous.datasets)
    # A manual decision replaces an automatic entry, so a later public
    # observation cannot undo it.
    datasets[dataset_id] = {
        "evidence": "manual",
        "observed_at": observed_at(now),
    }
    return datasets


def manual_restoration(previous, dataset_id):
    if dataset_id not in previous.datasets:
        raise WithdrawalError("withdrawal_not_listed")
    return {
        key: entry
        for key, entry in previous.datasets.items()
        if key != dataset_id
    }


def _candidates(catalog, datasets, public):
    """Return newly missing datasets, and withdrawn ones to ask about again."""
    missing = sorted(
        key
        for key, name in catalog.items()
        if name not in public and key not in datasets
    )
    automatic = sorted(
        key
        for key, entry in datasets.items()
        if entry["evidence"] != "manual" and key in catalog
    )
    return missing, automatic


def _cursor(catalog, datasets, candidates, index):
    # The prefix is safe to skip only if it still describes the same checks.
    prefix = [
        (key, catalog[key], key in datasets) for key in candidates[:index]
    ]
    digest = hashlib.sha256(canonical_json(prefix)).hexdigest()
    return candidates[index] + ":" + digest


def _start(catalog, datasets, candidates, resume):
    key = (resume or "").partition(":")[0]
    if key in candidates:
        index = candidates.index(key)
        if resume == _cursor(catalog, datasets, candidates, index):
            return index
    return 0


def _resume(catalog, public, plan, key):
    # Account for withdrawals and restorations published with the cursor.
    datasets = planned_datasets(plan)
    missing, automatic = _candidates(catalog, datasets, public)
    remaining = missing + automatic
    return _cursor(catalog, datasets, remaining, remaining.index(key))


def plan_visibility(
    catalog,
    previous,
    *,
    names,
    state,
    deadline,
    accepted=frozenset(),
    resume=None,
):
    """Decide changes from upstream answers without writing anything.

    ``names(deadline)`` lists public dataset names and must raise rather than
    return a partial list; ``state(dataset_id, deadline)`` returns one of the
    ``visibility`` states. ``accepted`` datasets may be missing without
    counting toward the limit, but the source must still confirm each one.
    """
    try:
        public = names(deadline)
    except (OSError, ValueError):
        raise WithdrawalError("withdrawal_source_unavailable") from None
    now = time.time()
    missing, automatic = _candidates(catalog, previous.datasets, public)
    plan = {
        "previous": previous,
        "withdraw": {},
        "restore": [],
        "unknown": 0,
        "resume": "",
    }
    limit = max(ANOMALY_MINIMUM, math.ceil(len(catalog) * ANOMALY_FRACTION))
    if len(set(missing) - accepted) > limit:
        raise MissingLimitError(missing)
    budget = MAX_CONFIRMATIONS
    pause = source.REQUEST_INTERVAL_SECONDS
    # Only ask if a slow answer still fits. An answer that the end of the
    # check cut off would discard the earlier ones.
    last_start = deadline - pause - visibility.REQUEST_SECONDS
    # Renamed public datasets can stay missing until the next refresh.
    candidates = missing + automatic
    start = _start(catalog, previous.datasets, candidates, resume)
    for index, key in enumerate(candidates[start:], start):
        if budget <= 0 or time.monotonic() >= last_start:
            plan["resume"] = _resume(catalog, public, plan, key)
            plan["unknown"] += len(candidates) - index
            break
        budget -= 1
        time.sleep(pause)
        answer = state(key, deadline)
        if key in previous.datasets:
            if answer == visibility.PUBLIC:
                plan["restore"].append(key)
            elif answer == visibility.UNKNOWN:
                plan["unknown"] += 1
        elif answer in {visibility.NOT_FOUND, visibility.PRIVATE}:
            plan["withdraw"][key] = {
                "evidence": answer,
                "observed_at": observed_at(now),
            }
        elif answer != visibility.PUBLIC:
            plan["unknown"] += 1
    return plan


def planned_datasets(plan):
    datasets = {
        key: entry
        for key, entry in plan["previous"].datasets.items()
        if key not in plan["restore"]
    }
    datasets.update(plan["withdraw"])
    return datasets
