"""Archive one verified idle job, retaining evidence before exact cleanup."""

import os
import stat
from pathlib import Path

from search.operations.shared import private_io

from . import archive_receipt as receipt
from . import identity, queue, sources
from .pueue import JobError, Pueue, require

LOCK_REASON = "queued fixed job"
PHASES = ("prepared", "removing_task", "removing_source", "moving")
INTENT_FIELDS = {
    "schema_version",
    "job_id",
    "request_sha256",
    "files",
    "source",
    "source_artifact",
    "task_id",
    "cancelled",
    "active",
    "phase",
    "locks",
    "task",
}


def _idle(registry, *, absent=None):
    state = queue.queue_state(registry)
    for row in state["tasks"].values():
        require(
            set(row["status"]) == {"Done"}
            and type(row["status"]["Done"]) is dict
            and row["status"]["Done"].get("result") == "Success",
            "archive_queue_not_idle",
        )
        identifier = row["label"].removeprefix("depositarai-")
        require(
            queue.result(registry, identifier)["status"]
            in identity.TERMINAL - {"cancelled"},
            "archive_peer_unverified",
        )
    if absent is not None:
        require(str(absent) not in state["tasks"], "archive_task_not_removed")
    return state


def _active(registry, *, cancelled):
    path = Path(registry["root"]) / "active.json"
    if not receipt.exists(path):
        require(cancelled, "archive_active_evidence_missing")
        return None
    active = identity.read(path)
    if type(active) is not dict:
        raise JobError("job_archive_recovery_required")
    require(
        set(active) == {"job_id", "status"}
        and type(active["job_id"]) is str
        and identity.JOB_ID.fullmatch(active["job_id"])
        and active["status"] == "clean",
        "archive_recovery_required",
    )
    require(
        queue.result(registry, active["job_id"])["status"]
        in identity.TERMINAL - {"cancelled"},
        "archive_active_unverified",
    )
    return active


def _checkpoint(registry, intent, *, absent=None):
    require(_locks(registry) == intent["locks"], "archive_lock_changed")
    state = _idle(registry, absent=absent)
    require(
        _active(registry, cancelled=intent["cancelled"]) == intent["active"],
        "archive_active_changed",
    )
    require(_locks(registry) == intent["locks"], "archive_lock_changed")
    return state


def _locks(registry):
    proof = {}
    fd = private_io.open_directory(Path(registry["root"]))
    try:
        for name in ("submissions.lock", "execution.lock"):
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            require(
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.geteuid()
                and stat.S_IMODE(info.st_mode) == 0o600
                and info.st_nlink == 1,
                "archive_lock_changed",
            )
            proof[name] = list(private_io.identity(info))
    finally:
        os.close(fd)
    return proof


def _source(registry, directory, request, *, expected=None, unlocked=False):
    frozen = directory / "source"
    fd = private_io.open_directory(frozen)
    try:
        info = os.fstat(fd)
        require(
            str(frozen) != request["source"]
            and identity.path(request["source"]) != frozen,
            "archive_source_invalid",
        )
        require(
            queue.revision(frozen) == request["revision"],
            "archive_source_changed",
        )
        common = identity.common_directory(frozen)
        require(
            common == identity.common_directory(registry["operator_source"]),
            "archive_source_repository_changed",
        )
        clean = queue.command(
            [
                "git",
                "-c",
                "core.hooksPath=/dev/null",
                "-C",
                frozen,
                "status",
                "--porcelain",
                "--untracked-files=all",
                "--ignored",
            ]
        )
        require(
            clean.returncode == 0 and not clean.stdout,
            "archive_source_not_empty",
        )
        rows = receipt.registration(registry, frozen)
        fixed = {
            b"worktree " + os.fsencode(frozen),
            b"HEAD " + request["revision"].encode(),
            b"detached",
        }
        require(
            rows == fixed | {b"locked " + LOCK_REASON.encode()}
            or unlocked
            and rows == fixed,
            "archive_source_registration_changed",
        )
        proof = {
            "revision": request["revision"],
            "inode": [info.st_dev, info.st_ino],
            "repository_sha256": identity.digest(str(common)),
        }
        require(
            expected is None or expected == proof, "archive_source_changed"
        )
        private_io.verify_directory(fd, frozen)
        return proof, rows == fixed | {b"locked " + LOCK_REASON.encode()}
    finally:
        os.close(fd)


def _clear_intent(registry, intent):
    root = Path(registry["root"])
    require(
        identity.read(root / "archive-intent.json") == intent,
        "archive_intent_changed",
    )
    require(_locks(registry) == intent["locks"], "archive_lock_changed")
    fd = private_io.open_directory(root)
    try:
        os.unlink("archive-intent.json", dir_fd=fd)
        os.fsync(fd)
    finally:
        os.close(fd)


def _summary(identifier):
    return {"job_id": identifier, "status": "archived"}


def _remove_frozen_source(
    registry, directory, request, intent, task_id, intent_file
):
    if intent["phase"] == "removing_source":
        _checkpoint(registry, intent, absent=task_id)
        if receipt.exists(directory / "source"):
            _, locked = _source(
                registry,
                directory,
                request,
                expected=intent["source"],
                unlocked=True,
            )
            if locked:
                _checkpoint(registry, intent, absent=task_id)
                receipt.git(
                    registry, "worktree", "unlock", str(directory / "source")
                )
            _source(
                registry,
                directory,
                request,
                expected=intent["source"],
                unlocked=True,
            )
            _checkpoint(registry, intent, absent=task_id)
            receipt.git(
                registry, "worktree", "remove", str(directory / "source")
            )
        receipt.source_removed(registry, directory / "source")
        intent["phase"] = "moving"
        queue.write(intent_file, intent, replace=True)


def _validate_intent(intent: object, identifier, locks):
    if type(intent) is not dict:
        raise JobError("job_archive_recovery_required")
    require(
        set(intent) == INTENT_FIELDS
        and type(intent["schema_version"]) is int
        and intent["schema_version"] == 1
        and intent.get("job_id") == identifier
        and intent.get("phase") in PHASES
        and type(intent["task_id"]) is int
        and intent["task_id"] >= 0
        and type(intent["cancelled"]) is bool,
        "archive_recovery_required",
    )
    require(intent["locks"] == locks, "archive_lock_changed")
    return intent


def _archive(registry, identifier, locks):
    root = Path(registry["root"])
    source, target = root / "jobs" / identifier, root / "archive" / identifier
    intent_file = root / "archive-intent.json"
    require(_locks(registry) == locks, "archive_lock_changed")
    intent = (
        identity.read(intent_file) if receipt.exists(intent_file) else None
    )
    if intent is not None:
        intent = _validate_intent(intent, identifier, locks)
    require(
        not (receipt.exists(source) and receipt.exists(target)),
        "archive_duplicate_job",
    )
    if receipt.exists(target):
        manifest = receipt.verify_archived(registry, identifier, target)
        if intent is not None:
            require(
                intent["phase"] == "moving"
                and intent["files"] == manifest["files"]
                and intent["request_sha256"] == manifest["request_sha256"]
                and intent["source_artifact"] == manifest["source_artifact"]
                and intent["task"] == manifest["task"]
                and intent["source"]["repository_sha256"]
                == manifest["repository_sha256"],
                "archive_recovery_required",
            )
            _checkpoint(registry, intent, absent=intent["task_id"])
            _clear_intent(registry, intent)
        return _summary(identifier)

    directory, request, queued = queue.inputs(registry, identifier)
    require(directory == source, "archive_path_invalid")
    require(
        intent is None
        or intent["phase"] == "moving"
        or not receipt.exists(directory / "archive.json"),
        "archive_recovery_required",
    )
    result = queue.result(registry, identifier)
    require(result["status"] in identity.TERMINAL, "archive_not_terminal")
    files = queue.verified_evidence(registry, identifier)
    receipt.evidence_matches(directory, files, source=True)
    cancelled = result["status"] == "cancelled"
    if cancelled:
        saved = identity.read(directory / "result.json")
        require(
            type(saved) is dict
            and set(saved) == {"job_id", "status", "request_sha256"}
            and set(files)
            <= {
                "request.json",
                "queue.json",
                "result.json",
                "native-config.json",
                "quality-cases.json",
            },
            "archive_cancel_unverified",
        )
    active = _active(registry, cancelled=cancelled)
    state = _idle(registry)
    task_id = queued["task_id"]
    if intent is None:
        require(
            not receipt.exists(directory / "archive.json"),
            "archive_recovery_required",
        )
        require(
            (str(task_id) not in state["tasks"]) == cancelled,
            "archive_task_unverified",
        )
        os.close(private_io.open_directory(root / "archive", create=True))
        receipt.artifact_directory(registry, request["revision"], create=True)
        proof, _ = _source(registry, directory, request)
        intent = {
            "schema_version": 1,
            "job_id": identifier,
            "request_sha256": identity.digest(request),
            "files": files,
            "source": proof,
            "source_artifact": None,
            "task_id": task_id,
            "cancelled": cancelled,
            "active": active,
            "phase": "prepared",
            "locks": locks,
            "task": state["tasks"].get(str(task_id)),
        }
        queue.write(intent_file, intent)
    else:
        require(
            intent["request_sha256"] == identity.digest(request)
            and intent["files"] == files
            and intent["task_id"] == task_id
            and intent["cancelled"] is cancelled
            and intent["active"] == active,
            "archive_intent_changed",
        )
    receipt.task_proof(
        registry, identifier, queued, intent["task"], cancelled=cancelled
    )

    if intent["phase"] == "prepared":
        state = _checkpoint(registry, intent)
        require(
            (str(task_id) not in state["tasks"]) == cancelled,
            "archive_task_unverified",
        )
        _source(registry, directory, request, expected=intent["source"])
        intent["source_artifact"] = sources.preserve_bundle(
            directory / "source",
            receipt.artifact_directory(
                registry, request["revision"], create=True
            ),
            request["revision"],
        )
        state = _checkpoint(registry, intent)
        require(
            (str(task_id) not in state["tasks"]) == cancelled,
            "archive_task_unverified",
        )
        intent["phase"] = "removing_task"
        queue.write(intent_file, intent, replace=True)
    else:
        require(
            sources.verify_bundle(
                registry["operator_source"],
                receipt.artifact_directory(registry, request["revision"]),
                request["revision"],
            )
            == intent["source_artifact"],
            "archive_source_artifact_changed",
        )
    if intent["phase"] == "removing_task":
        state = _checkpoint(registry, intent)
        if str(task_id) in state["tasks"]:
            require(not cancelled, "archive_cancel_unverified")
            require(
                state["tasks"][str(task_id)] == intent["task"],
                "archive_task_changed",
            )
            Pueue(registry).call("remove", str(task_id))
        _checkpoint(registry, intent, absent=task_id)
        intent["phase"] = "removing_source"
        queue.write(intent_file, intent, replace=True)
    _remove_frozen_source(
        registry, directory, request, intent, task_id, intent_file
    )
    receipt.source_removed(registry, directory / "source")
    receipt.evidence_matches(directory, files)
    _checkpoint(registry, intent, absent=task_id)
    manifest = {
        "schema_version": 1,
        "job_id": identifier,
        "status": "archived",
        "request_sha256": intent["request_sha256"],
        "result_sha256": files["result.json"]["sha256"],
        "files": files,
        "source_artifact": intent["source_artifact"],
        "repository_sha256": intent["source"]["repository_sha256"],
        "source_removed": True,
        "task_removed": True,
        "task": intent["task"],
    }
    if receipt.exists(directory / "archive.json"):
        require(
            identity.read(directory / "archive.json") == manifest,
            "archive_manifest_changed",
        )
    else:
        queue.write(directory / "archive.json", manifest)
    archive_root = root / "archive"
    archive_fd = private_io.open_directory(archive_root, create=True)
    jobs_fd = private_io.open_directory(root / "jobs")
    try:
        require(not receipt.exists(target), "archive_duplicate_job")
        os.rename(
            identifier, identifier, src_dir_fd=jobs_fd, dst_dir_fd=archive_fd
        )
        os.fsync(jobs_fd)
        os.fsync(archive_fd)
    finally:
        os.close(jobs_fd)
        os.close(archive_fd)
    receipt.verify_archived(registry, identifier, target)
    _checkpoint(registry, intent, absent=task_id)
    _clear_intent(registry, intent)
    return _summary(identifier)


def archive(registry, identifier):
    """Archive only an idle verified job; leave uncertain steps for
    reconciliation.
    """
    require(
        type(identifier) is str and identity.JOB_ID.fullmatch(identifier),
        "id_invalid",
    )
    root = Path(registry["root"])
    with (
        queue.locked(root, "submissions.lock") as submitted,
        queue.locked(root, "execution.lock") as executed,
    ):
        try:
            require(
                type(submitted) is tuple and type(executed) is tuple,
                "archive_lock_proof_invalid",
            )
            locks = {
                "submissions.lock": list(submitted),
                "execution.lock": list(executed),
            }
            return _archive(registry, identifier, locks)
        except (Exception, KeyboardInterrupt) as error:
            if receipt.exists(root / "archive-intent.json"):
                raise JobError("job_archive_recovery_required") from None
            if isinstance(error, JobError):
                raise
            raise JobError("job_archive_invalid") from None
