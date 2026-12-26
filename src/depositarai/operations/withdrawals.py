"""Plan changes to the list of datasets withdrawn from search results.

The visibility check publishes the list and the conversation API applies it on
every request (see ``depositarai.eligibility``).

Automatic entries record the last definite withdrawal. They leave only
when the dataset is public again and the active catalog was compared with
the source after that withdrawal. A check asks only about datasets in the
current catalog. Manual entries leave only through an explicit restore.
"""

from __future__ import annotations

import math
import time
from collections.abc import Mapping, Sequence, Set
from typing import Any

from depositarai.ckan_ids import CKAN_UUID
from depositarai.eligibility import Withdrawals
from depositarai.operations.metadata_sync import (
    scan_pair,
    transport,
    visibility,
)
from depositarai.operations.shared.digests import canonical_json_sha256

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

    def __init__(self, datasets: list[str]):
        super().__init__("withdrawal_missing_limit")
        self.datasets = datasets


def observed_at(now: float):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))


def validate_dataset_id(dataset_id: str | None):
    if type(dataset_id) is not str or CKAN_UUID.fullmatch(dataset_id) is None:
        raise WithdrawalError("withdrawal_dataset_invalid")
    return dataset_id


def manual_withdrawal(previous: Withdrawals, dataset_id: str, *, now: float):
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


def manual_restoration(previous: Withdrawals, dataset_id: str):
    if dataset_id not in previous.datasets:
        raise WithdrawalError("withdrawal_not_listed")
    return {
        key: entry
        for key, entry in previous.datasets.items()
        if key != dataset_id
    }


def _candidates(
    catalog: Mapping[str, str],
    datasets: Mapping[str, Mapping[str, str]],
    public: Set[str],
):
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


def _cursor(
    catalog: Mapping[str, str],
    datasets: Mapping[str, Mapping[str, str]],
    candidates: Sequence[str],
    index: int,
):
    # The prefix is safe to skip only if it still describes the same checks.
    prefix = [
        (key, catalog[key], key in datasets) for key in candidates[:index]
    ]
    digest = canonical_json_sha256(prefix)
    return candidates[index] + ":" + digest


def _start(
    catalog: Mapping[str, str],
    datasets: Mapping[str, Mapping[str, str]],
    candidates: Sequence[str],
    resume: str | None,
):
    key = (resume or "").partition(":")[0]
    if key in candidates:
        index = candidates.index(key)
        if resume == _cursor(catalog, datasets, candidates, index):
            return index
    return 0


def _resume(
    catalog: Mapping[str, str],
    public: Set[str],
    plan: Mapping[str, Any],
    key: str,
):
    # Account for withdrawals and restorations published with the cursor.
    datasets = planned_datasets(plan)
    missing, automatic = _candidates(catalog, datasets, public)
    remaining = missing + automatic
    return _cursor(catalog, datasets, remaining, remaining.index(key))


def _apply_answer(
    plan: dict[str, Any], key: str, answer: str, compared: str, now: float
):
    if answer in visibility.GONE:
        plan["withdraw"][key] = {
            "evidence": answer,
            "observed_at": observed_at(now),
        }
    elif answer == visibility.PUBLIC:
        entry = plan["previous"].datasets.get(key)
        if entry is not None:
            if compared > entry["observed_at"]:
                plan["restore"].append(key)
            else:
                plan["waiting_for_refresh"] += 1
    else:
        raise WithdrawalError("withdrawal_source_unavailable")


def plan_visibility(
    catalog: Mapping[str, str],
    previous: Withdrawals,
    *,
    deadline: float,
    fetched_at: float | None,
    accepted: Set[str] = frozenset(),
    resume: str | None = None,
):
    """Decide changes from upstream answers without writing anything.

    A failed confirmation discards the plan. Accepted datasets may be
    missing without counting toward the limit, but still need confirmation.
    """
    try:
        public = visibility.public_names(deadline)
    except (OSError, ValueError):
        raise WithdrawalError("withdrawal_source_unavailable") from None
    now = time.time()
    compared = (
        observed_at(fetched_at)
        if fetched_at is not None
        and scan_pair.is_timestamp(fetched_at)
        and fetched_at <= now
        else ""
    )
    missing, automatic = _candidates(catalog, previous.datasets, public)
    plan = {
        "previous": previous,
        "withdraw": {},
        "restore": [],
        "waiting_for_refresh": 0,
        "unknown": 0,
        "resume": "",
    }
    limit = max(ANOMALY_MINIMUM, math.ceil(len(catalog) * ANOMALY_FRACTION))
    if len(set(missing) - accepted) > limit:
        raise MissingLimitError(missing)
    budget = MAX_CONFIRMATIONS
    pause = transport.REQUEST_INTERVAL_SECONDS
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
        answer = visibility.dataset_state(key, deadline)
        _apply_answer(plan, key, answer, compared, now)
    return plan


def planned_datasets(plan: Mapping[str, Any]):
    datasets = {
        key: entry
        for key, entry in plan["previous"].datasets.items()
        if key not in plan["restore"]
    }
    datasets.update(plan["withdraw"])
    return datasets
