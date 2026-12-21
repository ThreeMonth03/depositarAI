"""Shared release identity; refuse dirty production bytes without leaking
output.
"""

import hashlib
import re
import subprocess
import tarfile
from pathlib import Path

MAX_OUTPUT_BYTES = 64 * 1024
# Runtime and every currently used operator helper, not research/data
# artifacts.
SOURCE_PATHS = (
    "Makefile",
    "search",
    "web",
    "deploy",
    "scripts/depositarai.py",
    "scripts/k3s_refresh.py",
    "scripts/read_env.py",
    "scripts/search-lib.sh",
    "scripts/bootstrap-catalog.sh",
    "scripts/search_dictionary_permissions.py",
    "scripts/search_model_source.py",
    "scripts/validate_catalog_compose.py",
    "scripts/validate_search_web.py",
    "scripts/prepare_search_models.py",
    "scripts/search_jobs.py",
)


def run_captured_command(argv, *, timeout) -> subprocess.CompletedProcess[str]:
    """Run a command with a timeout and return its unchecked text output."""
    return subprocess.run(
        argv,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
    )


def _output(runner, argv):
    try:
        result = runner(argv, timeout=15)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("product_source_unavailable") from error
    if (
        result.returncode != 0
        or type(result.stdout) is not str
        or len(result.stdout.encode("utf-8")) > MAX_OUTPUT_BYTES
    ):
        raise ValueError("product_source_unavailable")
    return result.stdout.strip()


def require_clean_revision(repo_root: Path, runner=None) -> str:
    """Return one exact clean Git revision; no mutation, shell, or raw errors.

    runner(argv, *, timeout) returns CompletedProcess, matching doctor
    injection. Secrets/runtime mounts are ignored and never read; untracked
    production source is intentionally included rather than silently omitted
    from release.
    """
    runner = run_captured_command if runner is None else runner
    prefix = ["git", "-C", str(Path(repo_root))]
    revision = _output(runner, prefix + ["rev-parse", "HEAD"])
    if re.fullmatch(r"[0-9a-f]{40}", revision) is None:
        raise ValueError("product_source_revision_invalid")
    if _output(
        runner,
        prefix
        + [
            "status",
            "--porcelain",
            "--untracked-files=all",
            "--",
            *SOURCE_PATHS,
        ],
    ):
        raise ValueError("product_source_dirty")
    return revision


def _matches_archive_file(
    source: tarfile.TarFile, member: tarfile.TarInfo, path: Path
) -> bool:
    contents = source.extractfile(member) if member.isfile() else None
    if contents is None:
        return False
    with contents:
        return path.read_bytes() == contents.read()


def verify_archive_revision(root, revision, expected_sha256):
    """Match a source mount to an independently pinned Git archive."""
    archive = root / ".source.tar"
    with archive.open("rb") as stream:
        if (
            hashlib.file_digest(stream, "sha256").hexdigest()
            != expected_sha256
        ):
            return False
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r:") as source:
            if source.pax_headers.get("comment") != revision:
                return False
            paths = set(root.rglob("*")) - {archive}
            for member in source:
                path = root / member.name
                if path not in paths or path.is_symlink():
                    return False
                paths.remove(path)
                if member.isdir():
                    if not path.is_dir():
                        return False
                elif not _matches_archive_file(source, member, path):
                    return False
            return not paths
