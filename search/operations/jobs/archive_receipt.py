"""Verify retained job archives from their committed receipts."""

import hashlib
import os
import stat
from pathlib import Path, PurePosixPath

from search.operations.shared import private_io

from . import identity, sources
from .pueue import JobError, command, require

MAX_FILE = 8 * 1024**2
MAX_TOTAL = 32 * 1024**2
MAX_FILES = 64
MANIFEST_FIELDS = {
    "schema_version",
    "job_id",
    "status",
    "request_sha256",
    "result_sha256",
    "files",
    "source_artifact",
    "repository_sha256",
    "source_removed",
    "task_removed",
    "task",
}


def exists(path):
    try:
        Path(path).lstat()
        return True
    except FileNotFoundError:
        return False


def inventory(directory, *, source=False):
    found, total = {}, 0

    def walk(path, prefix, depth):
        nonlocal total
        require(depth <= 4, "archive_evidence_limit")
        fd = private_io.open_directory(path)
        try:
            for name in sorted(os.listdir(fd)):
                relative = prefix + name
                require(len(relative) <= 256, "archive_evidence_limit")
                if not prefix and name == "archive.json":
                    continue
                if not prefix and name == "source" and source:
                    continue
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    before = len(found)
                    walk(path / name, relative + "/", depth + 1)
                    require(len(found) > before, "archive_unknown_directory")
                else:
                    raw = private_io.read_file(
                        fd, name, mode=0o600, max_bytes=MAX_FILE
                    )
                    total += len(raw)
                    require(
                        total <= MAX_TOTAL and len(found) < MAX_FILES,
                        "archive_evidence_limit",
                    )
                    found[relative] = {
                        "bytes": len(raw),
                        "sha256": hashlib.sha256(raw).hexdigest(),
                    }
            private_io.verify_directory(fd, path)
        finally:
            os.close(fd)

    walk(Path(directory), "", 0)
    return found


def evidence_matches(directory, expected, *, source=False):
    require(
        type(expected) is dict
        and 3 <= len(expected) <= MAX_FILES
        and {"request.json", "queue.json", "result.json"} <= set(expected),
        "archive_evidence_invalid",
    )
    for name, record in expected.items():
        require(
            type(name) is str
            and 1 <= len(name) <= 256
            and not PurePosixPath(name).is_absolute()
            and PurePosixPath(name).as_posix() == name
            and not {".", "..", "source", "archive.json"}.intersection(
                PurePosixPath(name).parts
            )
            and type(record) is dict
            and set(record) == {"bytes", "sha256"}
            and type(record["bytes"]) is int
            and 1 <= record["bytes"] <= MAX_FILE
            and type(record["sha256"]) is str
            and identity.SHA256.fullmatch(record["sha256"]),
            "archive_evidence_invalid",
        )
    require(
        inventory(directory, source=source) == expected,
        "archive_evidence_changed",
    )


def git(registry, *arguments):
    result = command(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-C",
            registry["operator_source"],
            *arguments,
        ],
        timeout=60,
    )
    require(result.returncode == 0, "archive_git_failed")
    return result.stdout


def registration(registry, frozen):
    blocks = git(registry, "worktree", "list", "--porcelain", "-z").split(
        b"\0\0"
    )
    matching = [
        block.split(b"\0")
        for block in blocks
        if block.startswith(b"worktree " + os.fsencode(frozen) + b"\0")
    ]
    require(len(matching) <= 1, "archive_source_registration_changed")
    return set(matching[0]) - {b""} if matching else None


def source_removed(registry, frozen):
    require(
        not exists(frozen) and registration(registry, frozen) is None,
        "archive_source_not_removed",
    )


def artifact_directory(registry, revision, *, create=False):
    require(
        type(revision) is str and identity.REVISION.fullmatch(revision),
        "archive_source_invalid",
    )
    parent = Path(registry["root"]) / "archive-sources"
    os.close(private_io.open_directory(parent, create=create))
    return parent / revision


def task_proof(registry, identifier, queued, task, *, cancelled):
    if cancelled:
        require(task is None, "archive_task_unverified")
        return
    if type(task) is not dict or task.get("group") != "heavy":
        raise JobError("job_archive_task_unverified")
    status = task.get("status")
    if type(status) is not dict or set(status) != {"Done"}:
        raise JobError("job_archive_task_unverified")
    done = status["Done"]
    require(
        type(done) is dict and done.get("result") == "Success",
        "archive_task_unverified",
    )
    identity.task(
        registry,
        identifier,
        {"tasks": {str(queued["task_id"]): task}},
        queued["task_id"],
    )


def _verify_archived(registry, identifier, directory):
    require(
        type(identifier) is str and identity.JOB_ID.fullmatch(identifier),
        "id_invalid",
    )
    directory = identity.path(str(directory))
    require(
        directory == Path(registry["root"]) / "archive" / identifier,
        "archive_path_invalid",
    )
    record = identity.read(directory / "archive.json")
    if type(record) is not dict:
        raise JobError("job_archive_manifest_invalid")
    require(
        set(record) == MANIFEST_FIELDS
        and type(record["schema_version"]) is int
        and record["schema_version"] == 1
        and record["job_id"] == identifier
        and record["status"] == "archived"
        and record["source_removed"] is True
        and record["task_removed"] is True,
        "archive_manifest_invalid",
    )
    require(not exists(directory / "source"), "archive_evidence_changed")
    source_removed(
        registry, Path(registry["root"]) / "jobs" / identifier / "source"
    )
    evidence_matches(directory, record["files"])
    request, result = (
        identity.read(directory / "request.json"),
        identity.read(directory / "result.json"),
    )
    if type(request) is not dict or type(result) is not dict:
        raise JobError("job_archive_manifest_invalid")
    require(
        request.get("job_id") == identifier
        and type(request.get("revision")) is str
        and identity.REVISION.fullmatch(request["revision"])
        and record["request_sha256"] == identity.digest(request)
        and record["result_sha256"]
        == record["files"]["result.json"]["sha256"],
        "archive_manifest_invalid",
    )
    require(
        result.get("job_id") == identifier
        and result.get("status") in identity.TERMINAL,
        "archive_result_invalid",
    )
    queued = identity.read(directory / "queue.json")
    task_proof(
        registry,
        identifier,
        queued,
        record["task"],
        cancelled=result["status"] == "cancelled",
    )
    require(
        record["repository_sha256"]
        == identity.digest(
            str(identity.common_directory(registry["operator_source"]))
        ),
        "archive_source_repository_changed",
    )
    slot = artifact_directory(registry, request["revision"])
    require(
        sources.verify_bundle(
            registry["operator_source"], slot, request["revision"]
        )
        == record["source_artifact"],
        "archive_source_artifact_changed",
    )
    return record


def verify_archived(registry, identifier, directory):
    """Verify the committed manifest, retained files and source artifact."""
    try:
        return _verify_archived(registry, identifier, directory)
    except JobError:
        raise
    except (OSError, ValueError, TypeError, KeyError, UnicodeError):
        raise JobError("job_archive_manifest_invalid") from None
