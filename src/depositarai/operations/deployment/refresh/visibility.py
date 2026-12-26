"""Check or edit the withdrawal list mounted by the routed k3s API."""

import argparse
import json
import re
import subprocess
import sys
import time
from collections.abc import Mapping, Set
from http.client import HTTPException
from pathlib import Path
from typing import Any, NamedTuple

from depositarai import eligibility, private_io
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.errors import CatalogError
from depositarai.operations import refresh_policy, withdrawals
from depositarai.operations.deployment.refresh import (
    cluster as refresh_cluster,
)
from depositarai.operations.deployment.refresh import (
    difference,
    record,
    withdrawal_status,
)
from depositarai.operations.deployment.refresh import export as refresh_export
from depositarai.operations.deployment.refresh import status as refresh_status
from depositarai.operations.deployment.refresh.cluster import (
    inspect_kubeconfig,
    withdrawal_list,
)
from depositarai.operations.deployment.refresh.record import (
    SlotPendingError,
    require_clear_journal,
)
from depositarai.serialization import strict_json

CHECK = "check"
LIST = "list"
WITHDRAW = "add"
RESTORE = "remove"
# Remove after 2027-03-31: old launchers and the reader of differences.json
# use this spelling. Keep one entry per program across a rollback.
OLD_ACTIONS = {
    CHECK: "check-visibility",
    WITHDRAW: "withdraw-dataset",
    RESTORE: "restore-dataset",
}
RESUME = "visibility_resume"
OBSERVED = "visibility_observed"
# What stopped the command, by the step that it reached. The section
# "If it can't be taken out" of withdraw-a-dataset.md has an answer for each.
CAUSES = {
    "config": "settings_unreadable",
    "initialize": "refresh_root_unusable",
    "read_key": "api_key_unreadable",
    "verify_active": "site_differs_from_record",
    "read_catalog": "catalog_unreadable",
    "change_list": "list_not_changed",
}
# If kubectl has failed, its answer names the cause.
KUBECTL_CAUSES = (
    # This comes first, because the rest of that answer has names in it.
    (r"\(Forbidden\)", "kubernetes_right_missing"),
    (
        r"logged in to the server|provide credentials|x509:|error: stat /"
        r"|loading config file|invalid configuration",
        "kubeconfig_unusable",
    ),
    (r"was refused|Unable to connect", "kubernetes_unreachable"),
)


def routed_inputs(
    cluster: refresh_cluster.Cluster,
    config: Mapping[str, Any],
    fd: int,
    *,
    withdrawing: bool = False,
):
    try:
        journal = record.read_record(fd)
    except FileNotFoundError:
        journal = {}
        active = record.initial_catalog(config["seed"])
        service = cluster.get("service", record.API)
    else:
        if (
            not withdrawing
            or not journal.get("pending")
            or not (journal.get("active") and journal.get("service_uid"))
        ):
            require_clear_journal(journal)
        active = journal["active"]
        service = cluster.service(journal["service_uid"])
        # A failed final write leaves both slots. Only withdrawal may
        # use the pending one, subject to the same checks as active.
        candidate = journal.get("pending")
        if (
            candidate
            and candidate["slot"] == service["spec"]["selector"][record.SLOT]
        ):
            active = candidate
    refresh_cluster.check(
        service["spec"]["selector"][record.SLOT] == active["slot"]
    )
    refresh_cluster.check(
        cluster.endpoints(record.API) == [cluster.target(active)]
    )
    spec = cluster.get("deployment", record.name(active["slot"]))["spec"]
    listed = withdrawal_list(spec)
    manifest = cluster.version(service["spec"]["clusterIP"])[
        "catalog_manifest_sha256"
    ]
    refresh_cluster.check(manifest == active["manifest"])
    return active, listed, record.rollback_catalog(journal)


class Dataset(NamedTuple):
    name: str
    document: str
    presentation: str


def catalog_datasets(active: Mapping[str, Any]):
    bundle = CatalogBundle.load(
        Path(active["bundle_path"]),
        expected_manifest_sha256=active["manifest"],
    )
    refresh_cluster.check(
        bundle.bundle_id == active["bundle_id"] and bundle.documents
    )
    return {
        key: Dataset(
            row["name"],
            row["depositar_document_sha256"],
            bundle.presentation[key],
        )
        for key, row in bundle.by_id.items()
    }


def _standby(
    previous: Mapping[str, Any] | None,
    listed: eligibility.Withdrawals,
    active: Mapping[str, Dataset],
):
    if previous is None or not listed.ids:
        return frozenset(), None
    try:
        catalog = catalog_datasets(previous)
    except (CatalogError, OSError, ValueError, LookupError, TypeError):
        # An unreadable standby must block restorations, not new withdrawals.
        return listed.ids, None
    # A rollback can expose old text only where the verified document
    # or its presentation differs. A matching copy shares the newer read.
    different = {
        key
        for key in listed.ids & catalog.keys()
        if catalog[key] != active.get(key)
    }
    return different, previous.get("fetched_at")


def _last_observations(
    previous: eligibility.Withdrawals, data: Mapping[str, str]
):
    """Use later confirmations without changing the list read by the API."""
    if OBSERVED not in data:
        return previous
    times = strict_json(data.get(OBSERVED, "{}").encode())
    if not isinstance(times, dict):
        raise ValueError("withdrawal_observations_invalid")
    entries = {
        key: {
            **entry,
            "observed_at": max(entry["observed_at"], times.get(key, "")),
        }
        for key, entry in previous.datasets.items()
    }
    return eligibility.parse(eligibility.encode(previous.version, entries))


def publish(
    cluster: refresh_cluster.Cluster,
    configmap: Mapping[str, Any],
    previous: eligibility.Withdrawals,
    datasets: Mapping[str, Mapping[str, str]],
    *,
    checked_at: int | None,
    resume: str | None = None,
    waiting: Set[str] = frozenset(),
):
    # Manual changes can replace an automatic withdrawal for the same ID.
    changed = datasets.keys() != previous.datasets.keys() or (
        resume is None and datasets != previous.datasets
    )
    value = previous
    metadata = configmap["metadata"]
    patch = [
        {"op": "test", "path": "/metadata/" + field, "value": metadata[field]}
        for field in ("uid", "resourceVersion")
    ]
    if changed:
        raw = eligibility.encode(previous.version + 1, datasets)
        value = eligibility.parse(raw)
        patch.append(
            {
                "op": "replace",
                "path": "/data/" + eligibility.FILE_NAME,
                "value": raw.decode("ascii"),
            }
        )
    # Retain the last definite withdrawal even if the same ID was
    # already hidden. The API and download only need the list itself.
    observations = {
        key: entry["observed_at"]
        for key, entry in datasets.items()
        if entry["observed_at"] != value.datasets[key]["observed_at"]
    }
    observed = json.dumps(observations, sort_keys=True, separators=(",", ":"))
    if observed != configmap.get("data", {}).get(OBSERVED, "{}"):
        patch.append(
            {"op": "add", "path": "/data/" + OBSERVED, "value": observed}
        )
    saved = withdrawal_status.encode(value, waiting)
    if saved != configmap.get("data", {}).get(withdrawal_status.WAITING, ""):
        patch.append(
            {
                "op": "add",
                "path": "/data/" + withdrawal_status.WAITING,
                "value": saved,
            }
        )
    if checked_at is not None:
        patch.append(
            {
                "op": "add",
                "path": "/data/" + eligibility.CHECKED_AT,
                "value": str(checked_at),
            }
        )
    if resume is not None and resume != configmap["data"].get(RESUME, ""):
        patch.append({"op": "add", "path": "/data/" + RESUME, "value": resume})
    if len(patch) > 2:
        cluster.call(
            "patch",
            "configmap",
            metadata["name"],
            "--type=json",
            "--patch-file",
            "/dev/stdin",
            body=patch,
        )
    return value.report()


def publish_missing(
    cluster: refresh_cluster.Cluster,
    root: Path | str,
    configmap: Mapping[str, Any],
    previous: eligibility.Withdrawals,
    confirmed: Mapping[str, str],
):
    """Hide new withdrawals before the incumbent can become a standby."""
    new = confirmed.keys() - previous.ids
    if not new:
        return
    data = configmap["data"]
    datasets = dict(_last_observations(previous, data).datasets)
    now = withdrawals.observed_at(time.time())
    for key in new:
        datasets[key] = {"evidence": confirmed[key], "observed_at": now}
    refresh_export.offered(root).unlink(missing_ok=True)
    publish(
        cluster,
        configmap,
        previous,
        datasets,
        checked_at=None,
        waiting=withdrawal_status.waiting_ids(previous, data),
    )


def _check(
    catalog: Mapping[str, Dataset],
    previous: eligibility.Withdrawals,
    deadline: float,
    *,
    root: Path | str,
    data: Mapping[str, str],
    active: Mapping[str, Any],
    standby: Mapping[str, Any] | None,
):
    accepted = difference.accepted(root)
    deadline = min(deadline, time.monotonic() + withdrawals.CHECK_SECONDS)
    plan = withdrawals.plan_visibility(
        {key: row.name for key, row in catalog.items()},
        _last_observations(previous, data),
        fetched_at=active.get("fetched_at"),
        standby=_standby(standby, previous, catalog),
        deadline=deadline,
        resume=data.get(RESUME),
        accepted=frozenset(key for key, state in accepted if state is None),
    )
    if time.monotonic() >= deadline:
        raise withdrawals.WithdrawalError("withdrawal_source_unavailable")
    checked_at = int(time.time()) if not plan["unknown"] else None
    waiting = withdrawal_status.waiting_ids(previous, data)
    waiting.difference_update(plan["withdraw"], plan["restore"])
    waiting.update(plan["waiting"])
    return (
        {
            "status": "checked" if checked_at else "incomplete",
            **withdrawal_status.report(waiting),
        },
        withdrawals.planned_datasets(plan),
        checked_at,
        plan["resume"],
        waiting,
    )


def _manual(
    command: str,
    dataset_id: str,
    catalog: Mapping[str, Dataset],
    previous: eligibility.Withdrawals,
    data: Mapping[str, str],
):
    waiting = withdrawal_status.waiting_ids(previous, data) - {dataset_id}
    if command == WITHDRAW:
        if dataset_id not in catalog:
            raise withdrawals.WithdrawalError("withdrawal_dataset_unknown")
        return (
            {"status": "withdrawn"},
            withdrawals.manual_withdrawal(
                previous, dataset_id, now=time.time()
            ),
            None,
            None,
            waiting,
        )
    return (
        {"status": "restored"},
        withdrawals.manual_restoration(previous, dataset_id),
        None,
        None,
        waiting,
    )


def _list(previous: eligibility.Withdrawals, data: Mapping[str, str]):
    waiting = withdrawal_status.waiting_ids(previous, data)
    confirmed = _last_observations(previous, data)
    return {
        "status": "listed",
        "withdrawals": previous.report(),
        **withdrawal_status.report(waiting),
        "datasets": {
            key: {
                **entry,
                "reason": (
                    "waiting_for_refresh"
                    if key in waiting
                    else entry["evidence"]
                ),
            }
            for key, entry in confirmed.datasets.items()
        },
    }


def _named_id(catalog: Mapping[str, Dataset], name: str):
    matches = [key for key, value in catalog.items() if value.name == name]
    if not name or not matches:
        raise withdrawals.WithdrawalError("withdrawal_dataset_unknown")
    if len(matches) > 1:
        raise withdrawals.WithdrawalError("withdrawal_dataset_ambiguous")
    return withdrawals.validate_dataset_id(matches[0])


def run(
    config: Mapping[str, Any],
    command: str,
    dataset_id: str | None = None,
    progress: refresh_status.Progress | None = None,
    *,
    dataset_name: str | None = None,
):
    progress = refresh_status.Progress() if progress is None else progress
    root = Path(config["root"])
    manual = None
    if command in (WITHDRAW, RESTORE) and dataset_name is None:
        manual = command, withdrawals.validate_dataset_id(dataset_id)
    progress.stage = "initialize"
    with private_io.locked_directory(root) as fd:
        progress.stage = "read_key"
        cluster = refresh_cluster.Cluster(
            config, time.monotonic() + withdrawals.CHECK_SECONDS + 45
        )
        progress.stage = "verify_active"
        active, name, standby = routed_inputs(
            cluster, config, fd, withdrawing=command == WITHDRAW
        )
        progress.stage = "change_list"
        configmap = cluster.get("configmap", name)
        previous = eligibility.parse(
            configmap["data"][eligibility.FILE_NAME].encode("ascii")
        )
        if command == LIST:
            return _list(previous, configmap["data"])
        progress.stage = "read_catalog"
        catalog = {} if command == RESTORE else catalog_datasets(active)
        if dataset_name is not None:
            refresh_cluster.check(command == WITHDRAW and dataset_id is None)
            manual = command, _named_id(catalog, dataset_name)
        progress.stage = "change_list"
        try:
            if manual is None:
                changes = _check(
                    catalog,
                    previous,
                    cluster.deadline - 10,
                    root=config["root"],
                    active=active,
                    standby=standby,
                    data=configmap["data"],
                )
            else:
                changes = _manual(
                    *manual, catalog, previous, configmap["data"]
                )
        except withdrawals.MissingLimitError as error:
            reason, states = str(error), dict.fromkeys(error.datasets)
            report = {
                "status": "anomaly",
                "withdrawals": previous.report(),
                "reason": reason,
                "difference": difference.stop(
                    config["root"],
                    OLD_ACTIONS[command],
                    reason,
                    states,
                    {key: catalog[key].name for key in states},
                ),
            }
            return report | refresh_policy.next_step(report)
        report, datasets, checked_at, resume, waiting = changes
        # Even IDs outside this catalog may be needed on rollback.
        if len(datasets) > eligibility.MAX_DATASETS:
            return {
                "status": "failed",
                "reason": "withdrawal_list_full",
                "withdrawals": previous.report(),
                "limit": eligibility.MAX_DATASETS,
            }
        if datasets.keys() != previous.datasets.keys():
            # A withdrawn dataset must not stay in the file for download.
            refresh_export.offered(config["root"]).unlink(missing_ok=True)
        return {
            **report,
            "withdrawals": publish(
                cluster,
                configmap,
                previous,
                datasets,
                checked_at=checked_at,
                resume=resume,
                waiting=waiting,
            ),
        }


def find_cause(error: Exception, stage: str):
    subcommand = getattr(error, "kubectl_subcommand", None)
    if isinstance(error, SlotPendingError):
        return "slot_pending"
    # Then the settings don't name the key or the kubeconfig.
    if isinstance(error, KeyError) and stage == "read_key":
        return CAUSES["config"]
    if isinstance(error, subprocess.TimeoutExpired):
        return "kubernetes_unreachable"
    if subcommand is None:
        return CAUSES[stage]
    answer = (getattr(error, "stderr", None) or b"").decode(errors="replace")
    for text, cause in KUBECTL_CAUSES:
        if re.search(text, answer):
            return cause
    return CAUSES[stage] if subcommand == "patch" else "kubectl_failed"


def blocked(error: Exception, stage: str):
    """Report how far the command came, and what stopped it there."""
    report = {
        "status": "failed",
        "reason": "k3s_visibility_blocked",
        "stage": stage,
        "cause": find_cause(error, stage),
        "exception": type(error).__name__,
    }
    return report | refresh_policy.next_step(report)


def _message(report: Mapping[str, Any]):
    if report["status"] == "withdrawn":
        return "Check search for the dataset after about a minute."
    messages = {
        "withdrawal_dataset_unknown": "Check the name or ID and try again.",
        "withdrawal_dataset_ambiguous": (
            "Several datasets have this name. Use --dataset-id."
        ),
        "withdrawal_dataset_invalid": "Use a dataset ID or --dataset-name.",
        "withdrawal_already_manual": "You already withdrew this dataset.",
        "withdrawal_list_full": "The list is full. See Withdraw a dataset.",
        "refresh_lock_busy": "The refresh is busy. Try again later.",
    }
    return messages.get(report["reason"], "The withdrawal failed. See cause.")


def _arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    actions = parser.add_subparsers(dest="command", required=True)
    actions.add_parser(
        LIST, help="list the withdrawn datasets and what they wait for"
    )
    for command, old in OLD_ACTIONS.items():
        action = actions.add_parser(command, aliases=[old])
        action.set_defaults(command=command)
        if command == WITHDRAW:
            dataset = action.add_mutually_exclusive_group(required=True)
            dataset.add_argument("--dataset-id")
            dataset.add_argument("--dataset-name")
        elif command == RESTORE:
            action.add_argument("--dataset-id", required=True)
    return parser.parse_args()


def main():
    args = _arguments()
    progress = refresh_status.Progress()
    config = None
    try:
        config = strict_json(args.config.read_bytes())
        report = run(
            config,
            args.command,
            getattr(args, "dataset_id", None),
            progress,
            dataset_name=getattr(args, "dataset_name", None),
        )
    except BlockingIOError:
        report = {"status": "skipped", "reason": "refresh_lock_busy"}
    except withdrawals.WithdrawalError as error:
        report = {"status": "failed", "reason": str(error)}
    except (
        CatalogError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        HTTPException,
        subprocess.SubprocessError,
    ) as error:
        report = blocked(error, progress.stage)
    if (
        args.command == CHECK
        and isinstance(config, dict)
        and "kubeconfig" in config
    ):
        report = {**report, "kubeconfig": inspect_kubeconfig(config)}
    failed = report["status"] in {"anomaly", "failed", "incomplete"} or (
        report["status"] == "skipped" and args.command != CHECK
    )
    print(
        ("<3>" if failed and not sys.stderr.isatty() else "")
        + json.dumps(report),
        file=sys.stderr if failed else sys.stdout,
    )
    if args.command == WITHDRAW:
        print(_message(report), file=sys.stderr)
        # A refused lookup must leave even the download untouched.
        if report.get("reason") in {
            "withdrawal_dataset_unknown",
            "withdrawal_dataset_ambiguous",
            "withdrawal_dataset_invalid",
        }:
            return int(failed)
    # Without the settings, nobody knows where the file for download is.
    if (
        args.command != LIST
        and report["status"] != "skipped"
        and report.get("stage") != "config"
    ):
        refresh_export.replace_outdated(args.config)
    return int(failed)
