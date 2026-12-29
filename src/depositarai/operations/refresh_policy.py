"""Catalog refresh limits and sync outcomes shared by both operators."""

from __future__ import annotations

from collections.abc import Mapping, Set
from typing import Any

DEFAULT_MAX_MISSING = 20
DEFAULT_MAX_CHANGED = 200

_PAGE = "docs/guide/operations/nightly-refresh.md"
_WITHDRAW_PAGE = "docs/guide/operations/withdraw-a-dataset.md"
FILE_LIMIT_MINIMUMS = {
    "per_night": 0,
    "reread_per_night": 0,
    "minutes": 1,
    "mebibytes": 1,
    "pause_seconds": 1,
}


def file_limit_message(name: str):
    least = FILE_LIMIT_MINIMUMS[name]
    return f"files.{name}: expected an integer of {least} or more"


# The limits that an operator can accept.
ACCEPTABLE = {
    # Count missing and changed datasets after approved exceptions.
    "refresh_missing_limit",
    "refresh_changed_limit",
    # The next refresh retries missing datasets the source still lists.
    "refresh_unconfirmed_missing",
    "withdrawal_missing_limit",
}
_ACCEPT = (
    "Look at the source. If it really changed that much, accept the change "
    "with: scripts/depositarai.py k3s-difference "
    f"(see {_PAGE}#accept-a-large-change)"
)
_NEEDS_NEW_INDEX = {
    "refresh_count_anomaly",
    "catalog_embedding_identity_changed",
    # Too many datasets in this build need new vectors.
    "catalog_datasets_to_embed_limit",
    # Remove after 2027-03-31: older reports count the datasets that
    # needed new vectors under the following name.
    "catalog_shadow_cache_miss_limit",
}
# Only fixed codes may pass from the scheduled result to the site command.
PAUSE_REASONS = (
    ACCEPTABLE
    | _NEEDS_NEW_INDEX
    | {
        "catalog_rejected",
        "refresh_baseline_missing",
        "refresh_recipe_changed",
    }
)
_STOPPED = (
    "The program stopped before its end, so the site may still use an "
    "older list of withdrawn datasets."
)
_LOOK_UP = (
    "Look up the cause, repair it, and run the command again "
    f"(see {_WITHDRAW_PAGE}#if-it-cant-be-taken-out)"
)
# What happened, for each cause that refresh/visibility.py can report.
_VISIBILITY = {
    "slot_pending": "The last refresh was cut off. Finish it first.",
    "kubernetes_unreachable": "k3s doesn't answer.",
    "kubeconfig_unusable": (
        "Kubernetes doesn't accept the kubeconfig of the refresh, or the "
        "file is missing."
    ),
    "kubernetes_right_missing": (
        "Kubernetes refuses something to the user of the refresh."
    ),
    "kubectl_failed": (
        "The command for Kubernetes is missing, or the site lacks an object."
    ),
    "list_not_changed": (
        "Something else changed the list at the same moment, or it is damaged."
    ),
    "settings_unreadable": "Check that refresh-settings.json is readable.",
    "refresh_root_unusable": "Check the refresh root in the settings.",
    "api_key_unreadable": "Check the api_key file in the settings.",
    "site_differs_from_record": (
        "Compare the slot in refresh.json with the one that site shows."
    ),
    "catalog_unreadable": "Check the catalog folder named in refresh.json.",
}
_BUILD = (
    "If this change is right, build a new index "
    f"(see {_PAGE}#when-the-index-must-be-built-again)"
)
_JOURNAL = {
    "k3s_refresh_settings_missing": (
        "refresh-settings.json isn't where the refresh looks for it. "
        "ExecStart in depositarai-k3s-refresh.service names the path. If the "
        "file is gone, put your copy back."
    ),
    "k3s_refresh_input_missing": (
        "The refresh root, a key or a certificate is missing. Check the "
        "paths in refresh-settings.json."
    ),
    "k3s_refresh_catalog_unreadable": (
        "The catalog folder that refresh.json or the settings name is "
        "missing or damaged. Put the same catalog back before you try again."
    ),
    "k3s_refresh_journal_mismatch": (
        "refresh.json is older than the running site or belongs to another. "
        "Put the newest copy back "
        "(see docs/guide/operations/recovery.md#the-record-is-lost-or-old)."
    ),
    "k3s_refresh_journal_missing": (
        "refresh.json is missing, although the site has changed its catalog. "
        "Put the newest copy back before a rollback or another refresh "
        "(see docs/guide/operations/recovery.md#the-record-is-lost-or-old)."
    ),
    "k3s_refresh_revision_mismatch": (
        "The checkout revision differs from the one recorded for the active "
        "catalog. Compare the running release and the refresh checkout "
        "(see docs/guide/operations/release.md#finish)."
    ),
}
# The other reasons, such as too little time, need nobody.
FILE_REASONS = {
    "files_reader_failed",
    "files_reader_not_started",
    "files_source_refused",
    "files_step_failed",
}
_FILES = (
    "The refresh worked, but it couldn't read the files of new datasets. If "
    f"this stays for several nights, see {_PAGE}#files-of-new-datasets"
)
_FILE_ACTIONS = {
    "not-found": "If the file is gone, you need do nothing.",
    "redirect": "Ask the publisher for a direct link.",
    "invalid-url": "Ask the publisher to correct the link.",
    "refused": "Check whether the source allows access.",
    "robots": "Check the source's robots.txt.",
    "http": "Check the HTTP status with file-problems.",
    "headers": "Ask the publisher to check the response headers.",
    "size": "Ask the publisher to check the file size.",
    "connection": "Check the source and the connection.",
    "timeout": "Check whether the source responds in time.",
    "download": "Check the download with file-problems.",
    "reader": "Check the file reader.",
    "reader-timeout": "Check the file reader.",
}
_NEXT_STEPS = {
    "source_connection_failed": "Check the source and the connection.",
    "source_http_5xx": "Check the source. Its server returned an error.",
    "source_tls_certificate": "Check the source certificate.",
    "timeout": "Check the source and the refresh time limit.",
    "product_operation_busy": (
        "Check what else worked in the refresh root at that time: a release, "
        "install or the hourly check."
    ),
    "outside_start_window": "Check the timer and the clock.",
    "start_window_missed_after_lock": (
        "Check what else kept the machine busy at that time."
    ),
    "scheduler_capacity_unavailable": "Check access to nodes and Pods.",
    "blocked": "Check the certificates.",
    "k3s_refresh_file_limit_invalid": "Check the file limits and run install.",
    **dict.fromkeys(FILE_REASONS, _FILES),
    "refresh_index_mismatch": (
        "Check the active index against the catalog. If it is damaged, "
        "see docs/guide/operations/recovery.md#the-index-is-gone-or-damaged."
    ),
    **_JOURNAL,
    "k3s_refresh_slot_pending": (
        "Finish the interrupted refresh before trying again "
        "(see docs/guide/operations/recovery.md"
        "#finish-an-interrupted-refresh)"
    ),
    "refresh_baseline_missing": (
        "Check the serving catalog with site. Restore the matching catalog "
        "before retrying the refresh "
        f"(see {_PAGE}#it-has-paused)."
    ),
    "refresh_recipe_changed": (
        "The rules for building the previous catalog are older or unknown. "
        "Check both catalogs with k3s-difference before you let the refresh "
        "delete the previous one "
        f"(see {_PAGE}#it-has-paused)."
    ),
    "k3s_visibility_blocked": f"{_STOPPED} {_LOOK_UP}",
    "refresh_disabled": (
        "The settings turn the refresh off. To check what runs, see "
        "docs/guide/operations/recovery.md#see-what-is-running."
    ),
    "catalog_rejected": (
        "Check the source and serving catalog. When safe, run "
        "k3s-refresh CONFIG --resume "
        "(see docs/guide/operations/recovery.md#leave-a-wrong-catalog)."
    ),
    **dict.fromkeys(ACCEPTABLE, _ACCEPT),
    **dict.fromkeys(_NEEDS_NEW_INDEX, _BUILD),
}


FAILURE_REASONS = set(_NEXT_STEPS) - FILE_REASONS | {"refresh_space"}


def space_details(result: Mapping[str, Any]):
    """Keep only a positive shortage or a known failed measurement."""
    missing = result.get("missing_bytes")
    if type(missing) is int and missing > 0:
        return {"missing_bytes": missing}
    error = result.get("space_error")
    if error in ("index_size", "disk_usage"):
        return {"space_error": error}
    return {}


def _space_advice(result: Mapping[str, Any]):
    page = f"{_PAGE}#make-room-on-the-disk"
    details = space_details(result)
    if missing := details.get("missing_bytes"):
        return f"Need {missing} bytes more. Make room ({page})."
    if details.get("space_error") == "index_size":
        return f"Could not read the index size. Check the index ({page})."
    if details.get("space_error") == "disk_usage":
        return f"Check the catalog size and free disk space ({page})."
    return f"Check the catalog and index sizes. See Make room ({page})."


def failure_reason(result: Mapping[str, Any]):
    code = result.get("error_code") or result.get("reason")
    if result.get("stage") == "commit" and code not in tuple(_JOURNAL):
        return "k3s_refresh_slot_pending"
    return code


def _file_advice(files: Mapping[str, Any], code: str | None):
    if code is None:
        stopped = files.get("stopped_by")
        if f"files_{stopped}" in FILE_REASONS:
            code = f"files_{stopped}"
    causes = files.get("causes") or {}
    actions = dict.fromkeys(
        action for cause, action in _FILE_ACTIONS.items() if cause in causes
    )
    action = " ".join(actions)
    if code is None:
        return {"next_step": action} if action else {}
    if action:
        action = f"{action} See {_PAGE}#files-of-new-datasets"
    return {"reason": code, "next_step": action or _NEXT_STEPS[code]}


def warn_of_loss(count: int, shared: int):
    return 10 <= count <= shared and count * 100 >= shared


def _loss_warning(result: Mapping[str, Any]):
    if not (losses := result.get("lost_entries")):
        return ""
    examples = [
        f"{name} {row['count']}/{row['shared']} ({', '.join(row['examples'])})"
        for name, row in sorted(losses.items())
    ]
    return (
        "Many datasets no longer state what they stated before. See at the "
        "source whether the publishers removed it or its format changed: "
        f"{'; '.join(examples)}."
    )


def _success_advice(result: Mapping[str, Any], code: str | None):
    advice = _file_advice(result.get("files") or {}, code)
    if warning := _loss_warning(result):
        step = f"{advice.get('next_step', '')} {warning}"
        advice["next_step"] = step.strip()
    return advice


def next_step(result: Mapping[str, Any]):
    """Return what to do about the limit in this result.

    Every account of the host can read it, so it holds only fixed texts,
    numbers and public dataset IDs. A night that worked can still have a
    problem with the files or with entries that many datasets lost.
    """
    code = failure_reason(result)
    if result.get("status") == "skipped":
        return {}
    if code == "refresh_space":
        return {"next_step": _space_advice(result)}
    if code == "k3s_refresh_file_limit_invalid":
        field = result.get("file_limit")
        if isinstance(field, str) and field in FILE_LIMIT_MINIMUMS:
            return {
                "next_step": (
                    f"{file_limit_message(field)}. Correct the limit in the "
                    "site settings and run install again."
                )
            }
    if code is None or code in FILE_REASONS:
        return _success_advice(result, code)
    if code in ACCEPTABLE:
        # Whoever accepts the change should know what it takes away.
        step = f"{_loss_warning(result)} {_NEXT_STEPS[code]}"
        return {"next_step": step.strip()}
    if code not in _NEXT_STEPS:
        return {}
    cause = result.get("cause")
    if code == "k3s_visibility_blocked" and isinstance(cause, str):
        action = _VISIBILITY.get(cause)
        if action:
            return {"next_step": f"{_STOPPED} {action} {_LOOK_UP}"}
    return {"next_step": _NEXT_STEPS[code]}


def review(
    diff: Mapping[str, Any],
    max_missing: int,
    max_changed: int,
    *,
    explicit_profiles: bool = False,
    waived: Set[str] = frozenset(),
):
    """Decide what a sync diff against the routed bundle allows.

    The reasons that nobody can accept come first, so that an operator
    doesn't accept something in vain. Missing datasets are next: a source
    outage that hides datasets must not withdraw them from search.

    With automatic carry-forward, profile losses are part of the document
    diff and count toward the same limit as other changes. Explicit profile
    selections still pause for review when they alter existing context.

    :param waived: Datasets that don't count toward a limit, because an
        operator accepted them or the source confirmed that they are gone.
    :return: ``(status, reason, counts)``; ``status`` is ``changed``,
        ``unchanged`` or ``paused`` and ``reason`` names a pause.
    """
    counts = {key: len(diff[key]) for key in ("added", "missing", "changed")}
    if diff["status"] == "no_search_change":
        return "unchanged", None, counts
    missing = set(diff["missing"]) - waived
    changed = {item["dataset_id"] for item in diff["changed"]} - waived
    checks = (
        # No usable comparison with the catalog that serves searches.
        (diff["status"] == "review_required", "refresh_baseline_missing"),
        (
            "dataset_count_more_than_doubled" not in diff["review_reasons"],
            "refresh_count_anomaly",
        ),
        (len(missing) <= max_missing, "refresh_missing_limit"),
        (len(changed) <= max_changed, "refresh_changed_limit"),
        (
            not explicit_profiles
            or not any(
                "resource_context" in item["fields"]
                for item in diff["changed"]
            ),
            "refresh_profiles_changed",
        ),
    )
    for passed, reason in checks:
        if not passed:
            return "paused", reason, counts
    return "changed", None, counts


def skipped():
    """The result when another product operation holds the lock."""
    return {
        "schema_version": 1,
        "status": "skipped",
        "reason": "product_operation_busy",
    }
