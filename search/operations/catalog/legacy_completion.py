"""Read the Fess vector and import cleanup evidence for a running slot."""

from contextlib import contextmanager
from itertools import islice
import os
import re

from search.operations.catalog import commands, execution, results
from search.operations.catalog.policy import (
    CONTAINER_ID,
    LABEL_PREFIX,
    RuntimeError,
)
from search.operations.shared import private_io
from search.serialization import strict_json


RUN = r"[0-9a-f]{32}"
START = (
    "pass-started",
    "token-create-intent",
    "token-created",
    "scheduler-verified",
    "before-state",
)
JOB = (
    "scheduler-enable-intent",
    "scheduler-enabled",
    "job-start-intent",
    "job-started",
    "job-completed",
    "scheduler-restore-intent",
)
END = (
    "scheduler-restored",
    "after-state",
    "token-cleanup-intent",
    "token-revoked",
    "logout-intent",
    "session-logged-out",
    "pass-result",
)


def require(condition):
    if not condition:
        raise RuntimeError("catalog_vector_completion_evidence_missing")


@contextmanager
def _evidence(path, limit):
    fd = private_io.open_directory(path)
    try:
        with os.scandir(fd) as entries:
            names = {entry.name for entry in islice(entries, limit + 1)}
        require(len(names) <= limit)
        yield fd, names
        private_io.verify_directory(fd, path)
    finally:
        os.close(fd)


def _same(left, right):
    require(private_io.canonical(left) == private_io.canonical(right))


def require_no_helpers(context):
    output = commands.command_output(
        context["runner"],
        [
            "docker",
            "ps",
            "--all",
            "--no-trunc",
            "--quiet",
            "--filter",
            "label="
            + LABEL_PREFIX
            + "admin-project="
            + context["plan"]["project"],
        ],
    )
    require(not output.strip())


def admin_image(context):
    entry = execution.read_record(context["root"], "admin-image.json")
    image, labels = entry["image_id"], entry["labels"]
    reference = context["plan"]["project"] + "-catalog-admin:1"
    require(entry["reference"] == reference)
    base = labels[LABEL_PREFIX + "base"]
    _same(
        labels,
        execution.image_labels(
            context, "catalog-admin", entry["sources"], base
        ),
    )
    execution.verify_image(context, reference, image, labels)
    return image


def _container(value, identity):
    identifier = value["container_id"]
    require(type(identifier) is str and CONTAINER_ID.fullmatch(identifier))
    _same(value, {**identity, "container_id": identifier})
    return identifier


def verify_import(context, identity, image):
    path = context["root"] / "admin-operations"
    complete, pending = {}, set()
    with _evidence(path, 4 * 128 + 1) as (_, names):
        records = names - {"reconciled.json"}
        pattern = RUN + r"-(started|container|complete|failure)\.json"
        require(all(re.fullmatch(pattern, name) for name in records))
        runs = {name[:32] for name in records}
        require(len(runs) <= 128)
        for run in runs:
            ended = _import_run(context, path, names, identity, image, run)
            if ended is None:
                pending.add(run)
            else:
                complete[run] = ended
        if "reconciled.json" in names:
            reconciled = execution.read_record(path, "reconciled.json")
            record = complete[reconciled["run_id"]]
            resolved = reconciled["resolved_import_runs"]
            require(
                record["operation"] == "reconcile"
                and resolved == sorted(set(resolved))
            )
            _same(reconciled, {**record, "resolved_import_runs": resolved})
            require(set(resolved) <= pending)
            pending.difference_update(resolved)
        require(complete and not pending)


def _import_run(context, path, names, identity, image, run):
    def name(kind):
        return f"{run}-{kind}.json"

    started = execution.read_record(path, name("started"))
    operation = started["operation"]
    require(operation in {"import", "reconcile"})
    fixed = {
        **identity,
        "run_id": run,
        "admin_image_id": image,
        "operation": operation,
    }
    _same(started, {**fixed, "status": "started"})
    identifier = (
        _container(execution.read_record(path, name("container")), fixed)
        if name("container") in names
        else None
    )
    if name("complete") not in names:
        require(operation == "import")
        if name("failure") in names:
            failed = execution.read_record(path, name("failure"))
            reason = failed["error_type"]
            require(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,99}", reason))
            _same(
                failed,
                {**fixed, "status": "quarantined", "error_type": reason},
            )
        return None
    require(identifier is not None and name("failure") not in names)
    complete = execution.read_record(path, name("complete"))
    report = complete["result"]
    _same(
        complete,
        {
            **fixed,
            "status": "completed",
            "container_id": identifier,
            "result": report,
        },
    )
    results.validate_import(
        report,
        identity["bundle_id"],
        identity["manifest_sha256"],
        operation=operation,
    )
    require(report["document_count"] == context["plan"]["document_count"])
    return complete


def pass_result(directory, identity, recipe, image, inventory):
    with _evidence(directory, 4) as (_, names):
        require(
            names
            == {"started.json", "container.json", "complete.json", "events"}
        )
        started = execution.read_record(directory, "started.json")
        complete = execution.read_record(directory, "complete.json")
        fixed = {
            **identity,
            "operation": "vector-pass",
            "admin_image_id": image,
            "run_id": directory.name,
            "recipe_sha256": recipe,
            "pass_number": started["pass_number"],
            "expected_before_state_sha256": started[
                "expected_before_state_sha256"
            ],
        }
        _same(started, {**fixed, "status": "started"})
        identifier = _container(
            execution.read_record(directory, "container.json"), fixed
        )
        result = complete["result"]
        _same(
            complete,
            {
                **fixed,
                "status": "completed",
                "container_id": identifier,
                "helper_removed_verified": True,
                "result": result,
            },
        )
        _journal(directory / "events", fixed, result, inventory)
        return complete


def _journal(path, fixed, result, inventory):
    identity = {
        key: fixed[key]
        for key in ("run_id", "bundle_id", "manifest_sha256", "recipe_sha256")
    }
    require(all(result.get(key) == value for key, value in identity.items()))
    require(type(result["no_op"]) is bool)
    sequence = START + (() if result["no_op"] else JOB) + END
    payloads, previous, remaining = {}, "0" * 64, 64 * 1024**2
    with _evidence(path, len(sequence)) as (fd, names):
        require(len(names) == len(sequence))
        for number, event in enumerate(sequence, 1):
            raw = private_io.read_file(
                fd,
                f"{number:04d}-{event}.json",
                mode=0o600,
                max_bytes=min(8 * 1024**2, remaining),
            )
            remaining -= len(raw)
            record = strict_json(raw)
            body = {
                **identity,
                "schema_version": 1,
                "sequence": number,
                "event": event,
                "payload": record["payload"],
                "previous_sha256": previous,
            }
            previous = execution.digest_record(body)
            require(raw == private_io.canonical({**body, "sha256": previous}))
            payloads[event] = body["payload"]
    _same(payloads["pass-result"], result)
    _verify_cleanup(payloads, result)
    _verify_progress(payloads, result, inventory)


def _verify_cleanup(events, report):
    checks = (
        "scheduler_restored_disabled",
        "job_terminal_verified",
        "token_cleanup_verified",
        "progress_verified",
    )
    require(all(report[key] is True for key in checks))
    _same([report["generation_enabled"], report["schema_version"]], [False, 2])
    scheduler = report["scheduler_id"]
    require(type(scheduler) is str and scheduler)
    _same(
        events["scheduler-verified"],
        {"scheduler_id": scheduler, "available": "false", "running": False},
    )
    _same(
        events["scheduler-restored"],
        {"scheduler_id": scheduler, "job_id": report["job_id"]},
    )
    token = events["token-created"]["token_name"]
    require(re.fullmatch(r"depositar-import-[0-9a-f]{12}", token))
    for event in (
        "token-create-intent",
        "token-cleanup-intent",
        "token-revoked",
    ):
        _same(events[event], {"token_name": token})
    for event in ("logout-intent", "session-logged-out"):
        _same(events[event], {})
    if not report["no_op"]:
        _same(
            events["job-completed"],
            {"scheduler_id": scheduler, "job_id": report["job_id"]},
        )


def _partition(value, inventory, digest):
    require(
        set(value) == {"document_count", "done_entries", "pending_entries"}
    )
    done, pending = (
        tuple(map(tuple, value[field]))
        for field in ("done_entries", "pending_entries")
    )
    require(
        type(value["document_count"]) is int
        and value["document_count"] == len(inventory)
        and tuple(sorted(done + pending)) == inventory
        and tuple(sorted(done)) == done
        and tuple(sorted(pending)) == pending
        and execution.digest_record(value) == digest
    )
    return done, pending


def _verify_progress(events, result, inventory):
    before, _ = _partition(
        events["before-state"], inventory, result["before_state_sha256"]
    )
    after, pending = _partition(
        events["after-state"], inventory, result["after_state_sha256"]
    )
    require(set(before) <= set(after))
    progress = len(after) - len(before)
    counts = (
        "before_done_count",
        "done_count",
        "pending_count",
        "progress_count",
    )
    _same(
        [result[key] for key in counts],
        [len(before), len(after), len(pending), progress],
    )
    require(
        result["status"] == ("partial-clean" if pending else "complete-clean")
    )
    if result["no_op"]:
        require(not pending and not progress and result["job_id"] is None)
    else:
        require(
            1 <= progress <= 256
            and type(result["job_id"]) is str
            and result["job_id"]
        )


def passes(context, history, identity, digest, image):
    inventory = context["bundle"].expected_inventory_entries
    with _evidence(history, 129) as (_, names):
        runs = names - {"recipe.json"}
        require(
            1 <= len(runs) <= 128
            and all(re.fullmatch(RUN, name) for name in runs)
        )
        return [
            pass_result(history / name, identity, digest, image, inventory)
            for name in sorted(runs)
        ]
