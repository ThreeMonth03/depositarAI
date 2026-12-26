"""Plan changes to the list of datasets withdrawn from search results.

The visibility check publishes the list and the conversation API applies it on
every request (see ``depositarai.eligibility``).

Automatic entries record the last definite withdrawal. They leave only
when the dataset is public again and every distinct copy of its record in a
usable catalog was compared with the source after that withdrawal. A check
asks about the datasets of the current catalog. During a pending switch it
checks both catalogs and defers every restoration. Manual entries leave only
through an explicit restore.
"""

from __future__ import annotations

import math
import time
from collections.abc import Mapping, Sequence, Set
from typing import TypedDict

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


class VisibilityPlan(TypedDict):
    """Changes to publish together if the check stops before a request."""

    previous: Withdrawals
    withdraw: dict[str, dict[str, str]]
    restore: list[str]
    waiting: set[str]
    # Unasked IDs in this pass. An uncertain answer raises instead.
    unknown: int
    resume: str


def plan_visibility(
    catalog: Mapping[str, str],
    previous: Withdrawals,
    *,
    deadline: float,
    fetched_at: float | None,
    other: tuple[Set[str], float | None],
    accepted: Set[str] = frozenset(),
    resume: str | None = None,
) -> VisibilityPlan:
    """Confirm missing names first, then revisit automatic withdrawals.

    A failed answer discards the whole plan. A limit reached before the
    next request leaves a partial plan and a cursor for the next check.
    """
    try:
        public = visibility.public_names(deadline)
    except (OSError, ValueError):
        raise WithdrawalError("withdrawal_source_unavailable") from None
    now = time.time()
    compared = _comparison_time(fetched_at, now)
    different_ids, other_time = other
    # Both slots read the same list, including after a release rollback.
    oldest = min(compared, _comparison_time(other_time, now))

    missing, automatic = _candidates(catalog, previous.datasets, public)
    _check_missing_limit(len(catalog), missing, accepted)
    candidates = missing + automatic
    start = _resume_index(catalog, previous.datasets, candidates, resume)

    plan = VisibilityPlan(
        previous=previous,
        withdraw={},
        restore=[],
        waiting=set(),
        unknown=0,
        resume="",
    )
    budget = MAX_CONFIRMATIONS
    pause = transport.REQUEST_INTERVAL_SECONDS
    # Leave time for both the pause and the slowest permitted answer.
    last_start = deadline - pause - visibility.REQUEST_SECONDS
    for index, key in enumerate(candidates[start:], start):
        if budget <= 0 or time.monotonic() >= last_start:
            plan["resume"] = _cursor_after_changes(catalog, public, plan, key)
            plan["unknown"] = len(candidates) - index
            break
        budget -= 1
        time.sleep(pause)
        answer = visibility.dataset_state(key, deadline)
        read_at = oldest if key in different_ids else compared
        _apply_answer(plan, key, answer, read_at, now)
    return plan


def planned_datasets(plan: VisibilityPlan) -> dict[str, Mapping[str, str]]:
    """Apply the changes to a copy for publication and cursor calculation."""
    datasets = {
        key: entry
        for key, entry in plan["previous"].datasets.items()
        if key not in plan["restore"]
    }
    datasets.update(plan["withdraw"])
    return datasets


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


def observed_at(now: float):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))


def _comparison_time(fetched_at: float | None, now: float) -> str:
    """Return the catalog's comparison time, or "" if it cannot be used."""
    if (
        fetched_at is not None
        and scan_pair.is_timestamp(fetched_at)
        and fetched_at <= now
    ):
        return observed_at(fetched_at)
    return ""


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


def _check_missing_limit(
    catalog_size: int, missing: list[str], accepted: Set[str]
) -> None:
    """Approved IDs don't count toward the limit but still need answers."""
    limit = max(ANOMALY_MINIMUM, math.ceil(catalog_size * ANOMALY_FRACTION))
    if len(set(missing) - accepted) > limit:
        raise MissingLimitError(missing)


def _apply_answer(
    plan: VisibilityPlan, key: str, answer: str, compared: str, now: float
) -> None:
    if answer in visibility.GONE:
        plan["withdraw"][key] = {
            "evidence": answer,
            "observed_at": observed_at(now),
        }
        return
    if answer != visibility.PUBLIC:
        raise WithdrawalError("withdrawal_source_unavailable")

    entry = plan["previous"].datasets.get(key)
    if entry is None:
        return  # A renamed public dataset can stay missing until refresh.
    if compared > entry["observed_at"]:
        plan["restore"].append(key)
    else:
        plan["waiting"].add(key)


def _resume_index(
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


def _cursor_after_changes(
    catalog: Mapping[str, str],
    public: Set[str],
    plan: VisibilityPlan,
    key: str,
) -> str:
    """Find the first unchecked ID in the list the next check will see.

    A newly withdrawn ID moves from missing to automatic. Its old position
    can now point to a different dataset.
    """
    datasets = planned_datasets(plan)
    missing, automatic = _candidates(catalog, datasets, public)
    candidates = missing + automatic
    return _cursor(catalog, datasets, candidates, candidates.index(key))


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
