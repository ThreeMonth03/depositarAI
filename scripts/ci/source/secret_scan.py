"""Scan the commits that a clean checkout can reach for secrets."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[3]
REVISION = re.compile(r"[0-9a-f]{40}\Z")
TOOL_PINS = dict(
    line.split("=", 1)
    for line in (ROOT / "scripts/ci/install/tools.env")
    .read_text()
    .splitlines()
    if "=" in line
)
SCANNER_VERSION = TOOL_PINS["gitleaks_version"]
MAX_FILES = 20000
MAX_COMMAND_BYTES = 4 * 1024 * 1024
REVIEWED_MANIFEST = ".github/security/gitleaks-reviewed.json"
MAX_REVIEW_BYTES = 64 * 1024
MAX_REVIEW_ENTRIES = 256
REVIEW_REASONS = frozenset(
    {
        "public_artifact_digest",
        "public_source_revision",
        "nonsecret_argument_identifier",
    }
)


class ScanError(ValueError):
    """Fixed diagnostic code; do not leak subprocess output or private
    paths.
    """


def _run(argv, *, timeout=120, environment=None):
    try:
        result = subprocess.run(
            [str(value) for value in argv],
            env=environment,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ScanError("source_command_failed") from error
    if (
        result.returncode != 0
        or len(result.stdout) > MAX_COMMAND_BYTES
        or len(result.stderr) > MAX_COMMAND_BYTES
    ):
        raise ScanError("source_command_failed")
    return result.stdout


def _git(repo, *args):
    return _run(["git", "-C", repo, *args])


def _absolute_path(value):
    path = Path(value)
    if (
        not path.is_absolute()
        or ".." in path.parts
        or any(character in str(path) for character in "\x00\r\n")
        or path != path.resolve()
        or any(parent.is_symlink() for parent in (path, *path.parents))
    ):
        raise ScanError("source_path_invalid")
    return path


def _source_revision(repo):
    _git(repo, "diff", "--quiet", "HEAD", "--")
    if _git(
        repo,
        "status",
        "--porcelain",
        "--untracked-files=all",
        "--",
        ".github/workflows",
        "scripts/ci",
    ):
        raise ScanError("source_helpers_dirty")
    # Execute the checked-out guard in an isolated interpreter. Import caching
    # from a previous checkout must not substitute another release's guard.
    output = _run(
        [
            sys.executable,
            "-I",
            "-S",
            "-B",
            "-c",
            "import sys; from pathlib import Path; "
            "sys.path.insert(0, sys.argv[1] + '/src'); "
            "from depositarai.operations.shared.source_identity "
            "import require_clean_revision; "
            "print(require_clean_revision(Path(sys.argv[1])))",
            repo,
        ],
        timeout=45,
    ).strip()
    revision = output.decode("ascii")
    if REVISION.fullmatch(revision) is None:
        raise ScanError("source_revision_invalid")
    return revision


def _tree(repo, revision):
    raw = _git(repo, "ls-tree", "-rz", "--full-tree", revision)
    result = set()
    for record in raw.split(b"\x00"):
        if not record:
            continue
        description, name = record.split(b"\t", 1)
        mode, kind, _ = description.split()
        if kind != b"blob" or mode not in (b"100644", b"100755"):
            raise ScanError("source_tree_entry_unsupported")
        relative = name.decode("utf-8")
        _relative_name(relative)
        result.add(relative)
        if len(result) > MAX_FILES:
            raise ScanError("source_tree_too_large")
    return result


def _relative_name(name):
    path = PurePosixPath(name)
    if (
        not name
        or len(name) > 1024
        or path.is_absolute()
        or any(part in ("", ".", "..", ".git") for part in name.split("/"))
        or "\\" in name
        or any(character in name for character in "\x00\r\n")
    ):
        raise ScanError("source_path_invalid")


def _strict_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ScanError("source_review_manifest_invalid")
        result[key] = value
    return result


def _reviewed_entries(repo, revision, tree):
    """Load exact reviewed history positions from selected committed bytes.

    There is no environment override, automatic baseline or rule/path regex.
    A missing manifest means zero exceptions. New commits cannot match an old
    fingerprint even when a secret is added at the same path and line later.
    """
    if REVIEWED_MANIFEST not in tree:
        return [], None
    raw = _git(repo, "show", revision + ":" + REVIEWED_MANIFEST)
    if not 0 < len(raw) <= MAX_REVIEW_BYTES:
        raise ScanError("source_review_manifest_invalid")
    value = json.loads(
        raw,
        object_pairs_hook=_strict_object,
        parse_constant=lambda _: (_ for _ in ()).throw(
            ScanError("source_review_manifest_invalid")
        ),
    )
    if (
        type(value) is not dict
        or set(value) != {"schema_version", "entries"}
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or type(value["entries"]) is not list
        or len(value["entries"]) > MAX_REVIEW_ENTRIES
    ):
        raise ScanError("source_review_manifest_invalid")
    result = []
    seen = set()
    source_lines = {}
    for item in value["entries"]:
        if (
            type(item) is not dict
            or set(item) != {"fingerprint", "reasonCode"}
            or type(item["fingerprint"]) is not str
            or type(item["reasonCode"]) is not str
            or item["reasonCode"] not in REVIEW_REASONS
        ):
            raise ScanError("source_review_entry_invalid")
        fingerprint = item["fingerprint"]
        match = re.fullmatch(
            r"([0-9a-f]{40}):([^:]+):generic-api-key:([1-9][0-9]*)",
            fingerprint,
        )
        if match is None or fingerprint in seen:
            raise ScanError("source_review_fingerprint_invalid")
        commit, path, line = match[1], match[2], int(match[3])
        _relative_name(path)
        if line > 10000000:
            raise ScanError("source_review_fingerprint_invalid")
        _verify_reviewed_position(
            repo, revision, commit, path, line, source_lines
        )
        seen.add(fingerprint)
        result.append(fingerprint)
    return result, hashlib.sha256(raw).hexdigest()


def _verify_reviewed_position(
    repo, revision, commit, path, line, source_lines
):
    try:
        if (commit, path) not in source_lines:
            _git(repo, "merge-base", "--is-ancestor", commit, revision)
            source_lines[commit, path] = len(
                _git(repo, "show", commit + ":" + path).splitlines()
            )
        if line > source_lines[commit, path]:
            raise ScanError("source_review_line_unavailable")
    except ScanError as error:
        raise ScanError("source_review_position_unavailable") from error


def _scan(repo, revision, scanner, tree):
    scanner = _absolute_path(scanner)
    info = scanner.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_uid not in (0, os.geteuid())
        or info.st_mode & 0o022
        or not info.st_mode & 0o111
    ):
        raise ScanError("source_scanner_unsafe")
    if _run(
        [scanner, "version"], timeout=20
    ).strip() != SCANNER_VERSION.encode("ascii"):
        raise ScanError("source_scanner_version_invalid")
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("GITLEAKS_")
    }
    reviewed, review_digest = _reviewed_entries(repo, revision, tree)
    # Remerge diffs show resolution edits without replaying either branch.
    merge_options = ["--max-parents=2 --diff-merges=remerge"]
    if _git(repo, "rev-list", "--min-parents=3", "--max-count=1", revision):
        # Git only reconstructs two-parent merges. For an octopus merge,
        # one first-parent patch covers additions while limiting replay.
        merge_options.append("--min-parents=3 --diff-merges=first-parent")
    with tempfile.TemporaryDirectory(prefix="depositar-source-scan-") as raw:
        root = Path(raw)
        configuration = root / "default.toml"
        configuration.write_text(
            "[extend]\nuseDefault = true\n", encoding="ascii"
        )
        ignore = root / "reviewed.gitleaksignore"
        ignore.write_text(
            "".join(value + "\n" for value in reviewed), encoding="utf-8"
        )
        try:
            for options in merge_options:
                _run(
                    [
                        scanner,
                        "git",
                        "--config",
                        configuration,
                        "--gitleaks-ignore-path",
                        ignore,
                        "--ignore-gitleaks-allow",
                        "--redact=100",
                        "--no-banner",
                        "--log-level",
                        "error",
                        "--timeout",
                        "300",
                        f"--log-opts={options} {revision}",
                        repo,
                    ],
                    timeout=330,
                    environment=environment,
                )
        except ScanError as error:
            raise ScanError("source_secret_scan_failed") from error
    return {
        "path": REVIEWED_MANIFEST,
        "source_revision": revision if review_digest is not None else None,
        "sha256": review_digest,
        "fingerprint_count": len(reviewed),
    }


def scan(scanner, *, repo_root=ROOT):
    """Scan every commit that the checked-out revision can reach."""
    repo = _absolute_path(repo_root)
    revision = _source_revision(repo)
    if _git(repo, "rev-parse", "--is-shallow-repository").strip() != b"false":
        raise ScanError("source_history_incomplete")
    tree = _tree(repo, revision)
    return {
        "status": "scanned",
        "source_revision": revision,
        "tracked_file_count": len(tree),
        "scanner_version": SCANNER_VERSION,
        "reviewed_policy": _scan(repo, revision, scanner, tree),
    }


def main():
    scanner = os.environ.get("GITLEAKS_BINARY") or shutil.which("gitleaks")
    if not scanner:
        print("Set GITLEAKS_BINARY to the Gitleaks program.", file=sys.stderr)
        return 2
    try:
        report = scan(scanner)
    except (OSError, ValueError) as error:
        code = (
            str(error)
            if isinstance(error, ScanError)
            else "secret_scan_failed"
        )
        print(json.dumps({"status": "failed", "code": code}), file=sys.stderr)
        return 1
    print(json.dumps(report, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
