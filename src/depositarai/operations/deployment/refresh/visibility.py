"""Check or edit the withdrawal list mounted by the routed k3s API."""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Mapping, Set
from contextlib import suppress
from dataclasses import dataclass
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
COMMAND_ALIASES = {
    CHECK: "check-visibility",
    WITHDRAW: "withdraw-dataset",
    RESTORE: "restore-dataset",
}
ACTION_HELP = {
    CHECK: "do the hourly check now, which can also change the list",
    WITHDRAW: "take a dataset out of the search until you bring it back",
    RESTORE: (
        "show it again as the catalog has it. This doesn't ask the source, "
        "so look there first"
    ),
}
# Where to resume when the hourly check hits its time or request limit.
RESUME = "visibility_resume"
# Latest confirmations that withdrawn datasets are still missing or private.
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
# Why a check without a fault isn't "checked", and what to do then.
INCOMPLETE = {
    "slot_pending": (
        "The last refresh was cut off. Finish it "
        "(see docs/guide/operations/recovery.md"
        "#finish-an-interrupted-refresh). During these steps, this result is "
        "normal: every dataset was checked."
    ),
    "datasets_left": (
        "There was no time to ask the source about all datasets. "
        "Run the check again."
    ),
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


@dataclass(frozen=True)
class RoutedInputs:
    active: Mapping[str, Any]
    name: str
    other: Mapping[str, Any] | None = None
    pending: bool = False


def routed_inputs(
    cluster: refresh_cluster.Cluster,
    config: Mapping[str, Any],
    fd: int,
    *,
    command: str | None = None,
):
    try:
        journal = record.read_record(fd)
    except FileNotFoundError:
        service = cluster.get("service", record.API)
        journal = record.first_state(config["seed"], service)
    else:
        if (
            command not in (CHECK, WITHDRAW)
            or not journal.get("pending")
            or not (journal.get("active") and journal.get("service_uid"))
        ):
            require_clear_journal(journal)
        service = cluster.service(journal["service_uid"])

    active = journal["active"]
    pending = journal.get("pending")
    slot = service["spec"]["selector"][record.SLOT]
    if pending:
        other = pending
        if pending["slot"] == slot:
            active, other = pending, active
    else:
        record.require_current(journal, service)
        other = record.rollback_catalog(journal)
    refresh_cluster.check(active["slot"] == slot)
    refresh_cluster.check(
        cluster.endpoints(record.API) == [cluster.target(active)]
    )
    spec = cluster.get("deployment", record.api_name(slot))["spec"]
    name = withdrawal_list(spec)
    if command == CHECK and pending and other is not None:
        refresh_cluster.check(
            spec["selector"]["matchLabels"][record.SLOT] == slot
        )
        _check_other_slot(
            cluster, other, spec, pending_routed=active is pending
        )
    manifest = cluster.version(service["spec"]["clusterIP"])[
        "catalog_manifest_sha256"
    ]
    refresh_cluster.check(manifest == active["manifest"])
    return RoutedInputs(active, name, other, pending is not None)


def _check_other_slot(
    cluster: refresh_cluster.Cluster,
    other: Mapping[str, Any],
    spec: Mapping[str, Any],
    *,
    pending_routed: bool,
):
    # The pending record precedes creation of the candidate Deployment.
    slot = other["slot"]
    refresh_cluster.check(slot != spec["selector"]["matchLabels"][record.SLOT])
    row = cluster.call(
        "get",
        "deployment",
        record.api_name(slot),
        "--ignore-not-found",
        "-o",
        "json",
    )
    if row is None:
        refresh_cluster.check(not pending_routed)
        return
    refresh_cluster.check(
        row["spec"]["selector"]["matchLabels"][record.SLOT] == slot
    )
    refresh_cluster.check_withdrawals(spec, row["spec"])


class Dataset(NamedTuple):
    name: str
    document: str
    presentation: str


def catalog_bundle(active: Mapping[str, Any]):
    bundle = CatalogBundle.load(
        Path(active["bundle_path"]),
        expected_manifest_sha256=active["manifest"],
    )
    # The verified manifest requires at least one document.
    refresh_cluster.check(bundle.bundle_id == active["bundle_id"])
    return bundle


def catalog_datasets(active: Mapping[str, Any]):
    bundle = catalog_bundle(active)
    return {
        key: Dataset(
            row["name"],
            row["depositar_document_sha256"],
            bundle.presentation[key],
        )
        for key, row in bundle.by_id.items()
    }


def _other_comparison(
    other: Mapping[str, Any] | None,
    listed: eligibility.Withdrawals,
    active: Mapping[str, Dataset],
):
    if other is None or not listed.ids:
        return frozenset(), None
    try:
        catalog = catalog_datasets(other)
    except (CatalogError, OSError, ValueError, LookupError, TypeError):
        # An unreadable rollback catalog blocks restorations only.
        return listed.ids, None
    # A rollback can expose old text only where the verified document
    # or its presentation differs. A matching copy shares the newer read.
    different = {
        key
        for key in listed.ids & catalog.keys()
        if catalog[key] != active.get(key)
    }
    return different, other.get("fetched_at")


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
    patch = refresh_cluster.guarded_patch(metadata, [], fence=False)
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
    _remove_download(Path(root))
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
    routed: RoutedInputs,
):
    # A pending switch has no safe comparison time, even for IDs in
    # only one catalog. Both bundles were already read for the union.
    fetched_at = None
    other: tuple[Set[str], float | None] = (frozenset(), None)
    if not routed.pending:
        fetched_at = routed.active.get("fetched_at")
        other = _other_comparison(routed.other, previous, catalog)

    accepted = difference.accepted(root)
    deadline = min(deadline, time.monotonic() + withdrawals.CHECK_SECONDS)
    plan = withdrawals.plan_visibility(
        {key: row.name for key, row in catalog.items()},
        _last_observations(previous, data),
        fetched_at=fetched_at,
        other=other,
        deadline=deadline,
        resume=data.get(RESUME),
        accepted=frozenset(key for key, state in accepted if state is None),
    )
    if time.monotonic() >= deadline:
        raise withdrawals.WithdrawalError("withdrawal_source_unavailable")
    checked_at = (
        None if routed.pending or plan["unknown"] else int(time.time())
    )
    waiting = withdrawal_status.waiting_ids(previous, data)
    waiting.difference_update(plan["withdraw"], plan["restore"])
    waiting.update(plan["waiting"])
    report: dict[str, Any] = {"status": "checked"}
    if not checked_at:
        reason = "datasets_left" if plan["unknown"] else "slot_pending"
        report = {
            "status": "incomplete",
            "reason": reason,
            "next_step": INCOMPLETE[reason],
        }
    return (
        {**report, **withdrawal_status.report(waiting)},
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
    previous = _last_observations(previous, data)
    if command == WITHDRAW:
        if dataset_id not in catalog:
            raise withdrawals.WithdrawalError("withdrawal_dataset_unknown")
        return (
            {
                "status": "withdrawn",
                "dataset_id": dataset_id,
                "dataset_name": catalog[dataset_id].name,
            },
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


def _remove_download(root: Path):
    archive = refresh_export.offered(root)
    try:
        folder = private_io.open_directory_path(archive.parent)
    except FileNotFoundError:
        # A site without the download folder has no file to remove.
        return
    try:
        with suppress(FileNotFoundError):
            os.unlink(archive.name, dir_fd=folder)
        # A previous attempt may have removed the file but failed to sync.
        os.fsync(folder)
    finally:
        os.close(folder)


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
        routed = routed_inputs(cluster, config, fd, command=command)
        progress.stage = "change_list"
        configmap = cluster.get("configmap", routed.name)
        previous, _ = withdrawal_status.read_list(configmap["data"])
        if command == LIST:
            return _list(previous, configmap["data"])
        progress.stage = "read_catalog"
        catalog = {} if command == RESTORE else catalog_datasets(routed.active)
        if command == CHECK and routed.pending and routed.other is not None:
            catalog = catalog_datasets(routed.other) | catalog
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
                    routed=routed,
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
                    COMMAND_ALIASES[command],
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
            _remove_download(root)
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
    if isinstance(error, record.RefreshStateError) and not isinstance(
        error, SlotPendingError
    ):
        report["error_code"] = str(error)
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
    parser = argparse.ArgumentParser(
        description=(
            "List the datasets that are taken out of the search, take one "
            "out,\nor bring it back."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "The file comes first, also before the --help of an action:\n\n"
            "%(prog)s refresh-settings.json \\\n"
            "  add --dataset-name roadside-trees\n"
            "%(prog)s refresh-settings.json \\\n"
            "  remove --dataset-id ID\n\n"
            "add prints the ID. Write it down, because remove needs it."
        ),
    )
    parser.add_argument("config", type=Path, help="refresh-settings.json")
    actions = parser.add_subparsers(dest="command", required=True)
    actions.add_parser(
        LIST, help="list the withdrawn datasets and what they wait for"
    )
    for command, alias in COMMAND_ALIASES.items():
        action = actions.add_parser(
            command, aliases=[alias], help=ACTION_HELP[command]
        )
        action.set_defaults(command=command)
        if command == WITHDRAW:
            dataset = action.add_mutually_exclusive_group(required=True)
            dataset.add_argument("--dataset-id", help="ID of the dataset")
            dataset.add_argument(
                "--dataset-name",
                help=(
                    "last part of its address at the source, such as "
                    "roadside-trees, not its title"
                ),
            )
        elif command == RESTORE:
            action.add_argument(
                "--dataset-id",
                required=True,
                help="ID of the dataset, which add and list print",
            )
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
