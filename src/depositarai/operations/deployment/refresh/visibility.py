"""Check or edit the withdrawal list mounted by the routed k3s API."""

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from depositarai import eligibility, private_io
from depositarai.catalog.bundle import CatalogBundle
from depositarai.operations import refresh_policy, withdrawals
from depositarai.operations.deployment.refresh import difference
from depositarai.operations.deployment.refresh import export as refresh_export
from depositarai.operations.deployment.refresh import run as refresh
from depositarai.operations.metadata_sync import visibility
from depositarai.serialization import strict_json

CHECK = "check-visibility"
WITHDRAW = "withdraw-dataset"
RESTORE = "restore-dataset"


def routed_inputs(cluster, config, fd):
    try:
        journal = strict_json(
            private_io.read_file(
                fd, refresh.STATE, mode=0o600, max_bytes=32768
            )
        )
    except FileNotFoundError:
        active = {**config["seed"], "slot": "seed"}
        service = cluster.get("service", refresh.API)
    else:
        refresh.check("pending" not in journal)
        active = journal["active"]
        service = cluster.service(journal["service_uid"])
    refresh.check(service["spec"]["selector"][refresh.SLOT] == active["slot"])
    refresh.check(cluster.endpoints(refresh.API) == [cluster.target(active)])
    spec = cluster.get("deployment", refresh.name(active["slot"]))["spec"]
    pod = spec["template"]["spec"]
    [api] = pod["containers"]
    [mount] = [
        item for item in api["volumeMounts"] if item["name"] == "eligibility"
    ]
    refresh.check(
        mount["mountPath"] == str(eligibility.CONTAINER_ROOT)
        and mount.get("readOnly") is True
        and not (mount.keys() & {"subPath", "subPathExpr"})
    )
    [volume] = [
        item for item in pod["volumes"] if item["name"] == "eligibility"
    ]
    manifest = cluster.version(service["spec"]["clusterIP"])[
        "catalog_manifest_sha256"
    ]
    refresh.check(manifest == active["manifest"])
    return active, volume["configMap"]["name"]


def catalog_datasets(active):
    bundle = CatalogBundle.load(
        Path(active["bundle_path"]),
        expected_manifest_sha256=active["manifest"],
    )
    refresh.check(bundle.bundle_id == active["bundle_id"] and bundle.documents)
    return {row["dataset_id"]: row["name"] for row in bundle.documents}


def publish(cluster, configmap, previous, datasets, *, checked_at):
    changed = datasets != previous.datasets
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
    if checked_at is not None:
        patch.append(
            {
                "op": "add",
                "path": "/data/" + eligibility.CHECKED_AT,
                "value": str(checked_at),
            }
        )
    if changed or checked_at is not None:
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


def plan_changes(command, catalog, previous, dataset_id, deadline, *, root):
    if command == CHECK:
        accepted = difference.accepted(root)
        deadline = min(deadline, time.monotonic() + withdrawals.CHECK_SECONDS)
        plan = withdrawals.plan_visibility(
            catalog,
            previous,
            names=visibility.public_names,
            state=confirmed_state,
            now=time.time(),
            deadline=deadline,
            accepted=frozenset(
                key for key, state in accepted if state is None
            ),
        )
        if time.monotonic() >= deadline:
            raise withdrawals.WithdrawalError("withdrawal_source_unavailable")
        checked_at = int(time.time()) if not plan["unknown"] else None
        return (
            ("checked" if checked_at else "incomplete"),
            withdrawals.planned_datasets(plan),
            checked_at,
        )
    if command == WITHDRAW:
        if dataset_id not in catalog:
            raise withdrawals.WithdrawalError("withdrawal_dataset_unknown")
        return (
            "withdrawn",
            withdrawals.manual_withdrawal(
                previous, dataset_id, now=time.time()
            ),
            None,
        )
    return (
        "restored",
        withdrawals.manual_restoration(previous, dataset_id),
        None,
    )


def confirmed_state(dataset_id, deadline):
    state = visibility.dataset_state(dataset_id, deadline)
    if state == visibility.UNKNOWN:
        raise withdrawals.WithdrawalError("withdrawal_source_unavailable")
    return state


def run(config, command, dataset_id=None):
    if command != CHECK:
        withdrawals.validate_dataset_id(dataset_id)
    with private_io.locked_directory(Path(config["root"])) as fd:
        cluster = refresh.Cluster(
            config, time.monotonic() + withdrawals.CHECK_SECONDS + 45
        )
        active, name = routed_inputs(cluster, config, fd)
        configmap = cluster.get("configmap", name)
        previous = eligibility.parse(
            configmap["data"][eligibility.FILE_NAME].encode("ascii")
        )
        catalog = {} if command == RESTORE else catalog_datasets(active)
        try:
            status, datasets, checked_at = plan_changes(
                command,
                catalog,
                previous,
                dataset_id,
                cluster.deadline - 10,
                root=config["root"],
            )
        except withdrawals.MissingLimitError as error:
            reason, states = str(error), dict.fromkeys(error.datasets)
            report = {
                "status": "anomaly",
                "eligibility": previous.report(),
                "reason": reason,
                "difference": difference.stop(
                    config["root"], command, reason, states, catalog
                ),
            }
            return report | refresh_policy.next_step(report)
        if datasets != previous.datasets:
            # A withdrawn dataset must not stay in the file for download.
            refresh_export.offered(config["root"]).unlink(missing_ok=True)
        return {
            "status": status,
            "eligibility": publish(
                cluster, configmap, previous, datasets, checked_at=checked_at
            ),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    actions = parser.add_subparsers(dest="command", required=True)
    actions.add_parser(CHECK)
    for command in (WITHDRAW, RESTORE):
        actions.add_parser(command).add_argument("--dataset-id", required=True)
    args = parser.parse_args()
    try:
        report = run(
            strict_json(args.config.read_bytes()),
            args.command,
            getattr(args, "dataset_id", None),
        )
    except BlockingIOError:
        report = {"status": "skipped", "reason": "refresh_lock_busy"}
    except withdrawals.WithdrawalError as error:
        report = {"status": "failed", "reason": str(error)}
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ):
        report = {"status": "failed", "reason": "k3s_visibility_blocked"}
    failed = report["status"] in {"anomaly", "failed", "incomplete"} or (
        report["status"] == "skipped" and args.command != CHECK
    )
    print(
        ("<3>" if failed and not sys.stderr.isatty() else "")
        + json.dumps(report),
        file=sys.stderr if failed else sys.stdout,
    )
    if report["status"] != "skipped":
        refresh_export.replace_outdated(args.config)
    return int(failed)
