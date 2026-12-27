"""Run bounded, offline CSV and PDF extraction."""

from __future__ import annotations

import hashlib
import os
import re
import stat
import subprocess
import tempfile
import uuid
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.catalog.resources import MAX_CSV_COLUMNS, validate_csv_read
from depositarai.operations import dockerfile, image_recipes
from depositarai.operations.shared.bounded_process import captured_pipes
from depositarai.operations.shared.paths import repository_root
from depositarai.serialization import strict_json

EXTRACTOR_SCHEMA_VERSION = 1
# Main.java and Service.java have the same limit.
MAX_INPUT_BYTES = 64 * 1024**2
MAX_REPORT_BYTES = 512 * 1024
MAX_TEXT_CHARS = 65536
MAX_COLUMN_CHARS = 512
MAX_COLUMN_TOTAL_CHARS = 8192
MAX_ROWS_OBSERVED = 10000
ERROR_CODES = frozenset(
    {
        "document_extractor_build_failed",
        "document_extractor_cleanup_failed",
        "document_extractor_command_failed",
        "document_extractor_command_timeout",
        "document_extractor_image_invalid",
        "document_extractor_input_changed",
        "document_extractor_input_invalid",
        "document_extractor_inspect_failed",
        "document_extractor_operator_must_be_nonroot",
        "document_extractor_output_limit",
        "document_extractor_report_invalid",
        "document_extractor_settings_invalid",
        "document_extractor_source_invalid",
    }
)
_DOCKERFILE = "deploy/docker/extractor/Dockerfile"
BASE_IMAGE = dockerfile.base(_DOCKERFILE, "temurin-base")
LEGACY_BASE_IMAGE = (
    "ghcr.io/codelibs/fess:15.8.0@sha256:"
    "442a58831e87aae6ae22ef60e0536ececbda553bd5f5e8e5dc98cc022578dc75"
)
# The two Fess-based recipes shipped with resumable batch support.
LEGACY_SOURCE_IDENTITIES = frozenset(
    {
        "e33a7d83454ed1cd120d3cafae6e7459076b610b86ccc2bb530b6c61e8bf2a1c",
        "6f053634cd38d18354400359767a114c7e6673cab908748c0dbfbb8e2c00cb6c",
    }
)
# Keep checkpoints and completed profiles bound to their original Temurin
# recipe. Runtime image verification still requires the current base.
_PREVIOUS_TEMURIN_IMAGE = (
    "eclipse-temurin:21-jdk-jammy@sha256:"
    "4e61d0b3471137e239397789661f6adeaf8db9adcfae45916b22f628c8a32dc0"
)
_PREVIOUS_TEMURIN_SOURCES = frozenset(
    {
        "13ba82d17737b51434643ca7ec5cd0dd3760dcb9872a25174ec056023022ffa1",
        "0e4502990f8f24333b294f067150ecf666c6ce74bc1087d2f0cd4ecad8ff74d8",
        "2e916131d36794c2a19910cb1bdc38edb4e32b5c4750c6c81e7e80de3a4a6699",
        "14d004eba3344be74916056cfc721c111791ebdef50df4ee95c1c3cb728807b7",
        "35246e60b0fda2eaa4e0a39ea9b63e4142189349f67938f97ca25ecc02e09dc7",
    }
)
SUPPORTED_ENCODINGS = frozenset({"utf-8", "utf-8-sig", "utf-16", "cp950"})
HEADER_POLICIES = frozenset({"first_record", "absent"})
_SOURCE_FILES = (
    _DOCKERFILE,
    _DOCKERFILE + ".dockerignore",
    *image_recipes.NAMED_INPUTS["resource-extractor"],
)
_SOURCE_LABEL = "org.depositarai.extractor.source-sha256"
_BASE_LABEL = "org.depositarai.extractor.base"
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
_MIME = re.compile(r"[a-z0-9][a-z0-9.+_-]*/[a-z0-9][a-z0-9.+_-]*\Z")
_REPORT_KEYS = frozenset(
    {
        "schema_version",
        "status",
        "detected_mime",
        "input_sha256",
        "columns",
        "text",
        "text_truncated",
        "rows_observed",
        "rows_complete",
        "may_require_ocr",
    }
)


def receipt_base_image(source_sha256: str):
    """Return the base image recorded by the specified extractor recipe."""
    if source_sha256 in LEGACY_SOURCE_IDENTITIES:
        return LEGACY_BASE_IMAGE
    if source_sha256 in _PREVIOUS_TEMURIN_SOURCES:
        return _PREVIOUS_TEMURIN_IMAGE
    return BASE_IMAGE


_Runner = Callable[..., subprocess.CompletedProcess[bytes]]


class ExtractorError(ValueError):
    """A fixed diagnostic without resource bytes or Docker output."""


def operator_ids():
    """Return non-root effective IDs matching the owner of private input."""
    uid, gid = os.geteuid(), os.getegid()
    if 0 in (os.getuid(), os.getgid(), uid, gid):
        raise ExtractorError("document_extractor_operator_must_be_nonroot")
    return uid, gid


def _string(value: str, maximum: int):
    if type(value) is not str or len(value) > maximum or "\x00" in value:
        raise ExtractorError("document_extractor_report_invalid")
    try:
        value.encode("utf-8", "strict")
    except UnicodeError:
        raise ExtractorError("document_extractor_report_invalid") from None


def _validate_fields(value: Mapping[str, Any]):
    """Check the closed report fields and their resource bounds."""
    error = "document_extractor_report_invalid"
    if type(value) is not dict or set(value) not in (
        _REPORT_KEYS,
        _REPORT_KEYS | {"csv_read"},
        _REPORT_KEYS | {"page_count", "pages_with_text"},
        _REPORT_KEYS | {"password_required"},
        _REPORT_KEYS | {"time_cut"},
    ):
        raise ExtractorError(error)
    if (
        type(value["schema_version"]) is not int
        or value["schema_version"] != EXTRACTOR_SCHEMA_VERSION
        or type(value["status"]) is not str
        or value["status"]
        not in {"ok", "empty_text", "unsupported_format", "parse_error"}
    ):
        raise ExtractorError(error)
    mime = value["detected_mime"]
    _string(mime, 128)
    if mime and _MIME.fullmatch(mime) is None:
        raise ExtractorError(error)
    if type(value["input_sha256"]) is not str or not _HEX.fullmatch(
        value["input_sha256"]
    ):
        raise ExtractorError(error)
    columns = value["columns"]
    if type(columns) is not list or len(columns) > MAX_CSV_COLUMNS:
        raise ExtractorError(error)
    for column in columns:
        _string(column, MAX_COLUMN_CHARS)
    if sum(map(len, columns)) > MAX_COLUMN_TOTAL_CHARS:
        raise ExtractorError(error)
    _string(value["text"], MAX_TEXT_CHARS)
    if (
        type(value["text_truncated"]) is not bool
        or type(value["may_require_ocr"]) is not bool
        or value["rows_complete"] is not False
    ):
        raise ExtractorError(error)
    rows = value["rows_observed"]
    if rows is not None and (
        type(rows) is not int or not 0 <= rows <= MAX_ROWS_OBSERVED
    ):
        raise ExtractorError(error)
    return mime, columns, rows


def _validate_content(
    value: Mapping[str, Any],
    status: str,
    mime: str,
    columns: list[str],
    rows: int | None,
):
    """Check status-dependent content, PDF fields and OCR semantics."""
    error = "document_extractor_report_invalid"
    if status in {"unsupported_format", "parse_error"}:
        if columns or value["text"] or value["text_truncated"]:
            raise ExtractorError(error)
        if (
            rows is not None
            or value["may_require_ocr"]
            or "page_count" in value
        ):
            raise ExtractorError(error)
        return

    if mime not in {"text/csv", "text/plain", "application/pdf"}:
        raise ExtractorError(error)
    usable = bool(value["text"].strip() or any(c.strip() for c in columns))
    if (status == "ok") != usable:
        raise ExtractorError(error)
    if status == "empty_text" and columns:
        raise ExtractorError(error)
    if mime == "application/pdf" and (columns or rows is not None):
        raise ExtractorError(error)
    _validate_coverage(value, status, mime)


def _validate_coverage(value: Mapping[str, Any], status: str, mime: str):
    if "time_cut" in value and (
        value["time_cut"] is not True
        or mime != "application/pdf"
        or status != "ok"
        or not value["text_truncated"]
    ):
        raise ExtractorError("document_extractor_report_invalid")
    if "page_count" not in value:
        if value["may_require_ocr"] != (
            status == "empty_text" and mime == "application/pdf"
        ):
            raise ExtractorError("document_extractor_report_invalid")
        return
    pages, with_text = value["page_count"], value["pages_with_text"]
    if (
        mime != "application/pdf"
        or status not in {"ok", "empty_text"}
        or value["text_truncated"]
        or type(pages) is not int
        or type(with_text) is not int
        or not 0 <= with_text <= pages <= 2**31 - 1
        or (status == "ok") != (with_text > 0)
        or value["may_require_ocr"] != (with_text < pages or not pages)
    ):
        raise ExtractorError("document_extractor_report_invalid")


def _csv_read(value: Mapping[str, Any], columns: list[str]):
    error = "document_extractor_report_invalid"
    facts = value["csv_read"]
    if (
        type(facts) is not dict
        or facts.get("input_sha256") != value["input_sha256"]
    ):
        raise ExtractorError(error)
    settings = dict(facts)
    del settings["input_sha256"]
    try:
        settings = validate_csv_read(settings)
    except ValueError:
        raise ExtractorError(error) from None
    if (
        not columns
        or len(columns) != settings["column_count"]
        or settings["certain"]
        and (
            (value["rows_observed"] or 0) < 2
            or any(not name.strip() for name in columns)
            or len(set(columns)) != len(columns)
        )
    ):
        raise ExtractorError(error)
    return {**settings, "input_sha256": value["input_sha256"]}


def validate_report(
    value: Mapping[str, Any],
    *,
    expected_format: str | None = None,
    header_policy: str | None = None,
):
    """Validate the closed output contract, including empty-content
    semantics.
    """
    error = "document_extractor_report_invalid"
    if (
        expected_format is not None
        and (
            type(expected_format) is not str
            or expected_format not in {"CSV", "PDF"}
        )
    ) or (
        header_policy is not None
        and (
            type(header_policy) is not str
            or header_policy not in HEADER_POLICIES
        )
    ):
        raise ExtractorError(error)
    mime, columns, rows = _validate_fields(value)
    status = value["status"]
    _validate_content(value, status, mime, columns, rows)
    if "password_required" in value:
        _validate_password_error(value, expected_format)
    if header_policy == "absent" and columns:
        raise ExtractorError(error)
    if expected_format is not None and status in {"ok", "empty_text"}:
        allowed = (
            {"text/csv", "text/plain"}
            if expected_format == "CSV"
            else {"application/pdf"}
        )
        if mime not in allowed:
            raise ExtractorError(error)
    result = {**value, "columns": list(columns)}
    if "csv_read" in value:
        result["csv_read"] = _csv_read(value, columns)
    return result


def _validate_password_error(value: Mapping[str, Any], expected: str | None):
    if (
        value["password_required"] is not True
        or value["status"] != "parse_error"
        or value["detected_mime"] != "application/pdf"
        or expected == "CSV"
    ):
        raise ExtractorError("document_extractor_report_invalid")


def _run(
    argv: Sequence[str],
    *,
    timeout: float,
    max_bytes: int,
    environment: Mapping[str, str],
    cwd: Path | None = None,
):
    process = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
        env=environment,
        cwd=cwd,
        umask=0o077,
    )
    with captured_pipes(
        process,
        timeout=timeout,
        max_bytes=max_bytes,
        timeout_error=lambda: ExtractorError(
            "document_extractor_command_timeout"
        ),
        output_error=lambda: ExtractorError("document_extractor_output_limit"),
    ) as (remaining, stdout, stderr):
        try:
            status = process.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            raise ExtractorError(
                "document_extractor_command_timeout"
            ) from None
        return subprocess.CompletedProcess(
            argv, status, b"".join(stdout), b"".join(stderr)
        )


def _call(
    argv: Sequence[str],
    *,
    timeout: float,
    runner: _Runner | None,
    max_bytes: int = MAX_REPORT_BYTES,
    **options: Path,
):
    environment = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    }
    try:
        result = (
            _run(
                argv,
                timeout=timeout,
                max_bytes=max_bytes,
                environment=environment,
                **options,
            )
            if runner is None
            else runner(
                argv, timeout=timeout, environment=environment, **options
            )
        )
        if (
            type(result.returncode) is not int
            or type(result.stdout) is not bytes
            or type(result.stderr) is not bytes
        ):
            raise ExtractorError("document_extractor_command_failed")
        if len(result.stdout) + len(result.stderr) > max_bytes:
            raise ExtractorError("document_extractor_output_limit")
    except ExtractorError:
        raise
    except subprocess.TimeoutExpired:
        raise ExtractorError("document_extractor_command_timeout") from None
    except (OSError, ValueError, subprocess.SubprocessError):
        raise ExtractorError("document_extractor_command_failed") from None
    else:
        return result


@contextmanager
def _client():
    with tempfile.TemporaryDirectory(
        prefix="depositarai-extractor-client-"
    ) as name:
        config = Path(name)
        (config / "config.json").write_text('{"auths":{}}\n')
        yield [
            "docker",
            "--host",
            "unix:///var/run/docker.sock",
            "--config",
            name,
        ]


def _inspect(
    prefix: list[str],
    reference: str,
    runner: _Runner | None,
):
    result = _call(
        prefix + ["image", "inspect", "--format", "{{json .}}", reference],
        timeout=15,
        runner=runner,
    )
    if result.returncode:
        return None
    try:
        value = strict_json(result.stdout)
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise ExtractorError("document_extractor_image_invalid") from None
    if type(value) is not dict:
        raise ExtractorError("document_extractor_image_invalid")
    return value


def image_labels(source_sha256: str):
    """Return the labels that identify an image of this recipe."""
    return {_SOURCE_LABEL: source_sha256, _BASE_LABEL: BASE_IMAGE}


def _image_identity(value: Mapping[str, Any] | None, source_sha256: str):
    if type(value) is not dict or type(value.get("Config")) is not dict:
        raise ExtractorError("document_extractor_image_invalid")
    labels = value["Config"].get("Labels")
    image_id = value.get("Id")
    if (
        type(image_id) is not str
        or not _IMAGE_ID.fullmatch(image_id)
        or type(labels) is not dict
        or not image_labels(source_sha256).items() <= labels.items()
    ):
        raise ExtractorError("document_extractor_image_invalid")
    return {
        "image_id": image_id,
        "source_sha256": source_sha256,
        "base_image": BASE_IMAGE,
    }


def _source_file(root: Path, relative: str):
    path = root / relative
    descriptor = private_io.open_directory_path(path.parent)
    try:
        return private_io.read_file(
            descriptor, path.name, mode=0o644, max_bytes=128 * 1024
        )
    finally:
        os.close(descriptor)


def _source_files(source_root: str | Path):
    root = Path(source_root).absolute()
    try:
        return {name: _source_file(root, name) for name in _SOURCE_FILES}
    except (OSError, ValueError):
        raise ExtractorError("document_extractor_source_invalid") from None


def source_identity(source_root: str | Path):
    """Hash the same bounded recipe bytes used to build the extraction
    helper.
    """
    return _source_identity(_source_files(source_root))


def _source_identity(files: Mapping[str, bytes]):
    return hashlib.sha256(
        private_io.canonical(
            {
                name: hashlib.sha256(raw).hexdigest()
                for name, raw in files.items()
            }
        )
    ).hexdigest()


def build_image(
    source_root: str | Path,
    *,
    runner: _Runner | None = None,
):
    """Build or reuse the immutable helper identified by its exact source
    bytes.
    """
    files = _source_files(source_root)
    source_sha256 = _source_identity(files)
    if source_sha256 in LEGACY_SOURCE_IDENTITIES:
        raise ExtractorError("document_extractor_source_invalid")
    tag = "depositarai-resource-extractor:" + source_sha256
    with _client() as prefix:
        existing = _inspect(prefix, tag, runner)
        if existing is not None:
            return _image_identity(existing, source_sha256)
        with tempfile.TemporaryDirectory(
            prefix="depositarai-extractor-build-"
        ) as name:
            context = Path(name)
            for filename, raw in files.items():
                path = context / filename
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(raw)
            target = "resource-extractor"
            labels = [
                argument
                for name, value in image_labels(source_sha256).items()
                for argument in ("--set", f"{target}.labels.{name}={value}")
            ]
            result = _call(
                prefix
                + [
                    "buildx",
                    "bake",
                    "--progress=plain",
                    "--load",
                    "-f",
                    str(repository_root() / image_recipes.BAKE),
                    "--set",
                    f"{target}.tags={tag}",
                    *labels,
                    target,
                ],
                cwd=context,
                timeout=900,
                runner=runner,
                max_bytes=4 * 1024**2,
            )
            if result.returncode:
                raise ExtractorError("document_extractor_build_failed")
        return _image_identity(_inspect(prefix, tag, runner), source_sha256)


def _input_bytes(path: str | Path):
    path = Path(path).absolute()
    descriptor = None
    try:
        if path.resolve() != path:
            raise ExtractorError("document_extractor_input_invalid")
        mode = stat.S_IMODE(path.lstat().st_mode)
        if mode not in {0o400, 0o600}:
            raise ExtractorError("document_extractor_input_invalid")
        descriptor = private_io.open_directory_path(path.parent)
        return private_io.read_file(
            descriptor, path.name, mode=mode, max_bytes=MAX_INPUT_BYTES
        )
    except (OSError, ValueError):
        raise ExtractorError("document_extractor_input_invalid") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _cleanup(
    prefix: list[str],
    name: str,
    runner: _Runner | None,
):
    result = _call(prefix + ["rm", "--force", name], timeout=10, runner=runner)
    if result.returncode and not any(
        marker in result.stderr
        for marker in (b"No such container", b"No such object")
    ):
        raise ExtractorError("document_extractor_cleanup_failed")


def helper_exists(
    name: str,
    *,
    runner: _Runner | None = None,
):
    """Inspect only the exact durable attempt name; never remove a stale
    helper.
    """
    _helper_name(name)
    with _client() as prefix:
        result = _call(
            prefix + ["container", "inspect", "--format", "{{.Name}}", name],
            timeout=15,
            runner=runner,
            max_bytes=4096,
        )
    if result.returncode:
        if (
            b"No such container" in result.stderr
            or b"No such object" in result.stderr
        ):
            return False
        raise ExtractorError("document_extractor_inspect_failed")
    if result.stdout.strip() != ("/" + name).encode():
        raise ExtractorError("document_extractor_inspect_failed")
    return True


def _helper_name(name: str):
    if (
        type(name) is not str
        or re.fullmatch(r"depositarai-extract-[0-9a-f]{32}", name) is None
    ):
        raise ExtractorError("document_extractor_settings_invalid")


def extract(
    path: str | Path,
    expected_format: str,
    encoding: str = "utf-8",
    header_policy: str = "first_record",
    *,
    image: Mapping[str, Any],
    container_name: str | None = None,
    runner: _Runner | None = None,
):
    """Snapshot one private file, extract it offline, and verify its bound
    output.
    """
    uid, gid = operator_ids()
    if (
        type(expected_format) is not str
        or expected_format not in {"CSV", "PDF"}
        or type(encoding) is not str
        or encoding not in SUPPORTED_ENCODINGS
        or type(header_policy) is not str
        or header_policy not in HEADER_POLICIES
    ):
        raise ExtractorError("document_extractor_settings_invalid")
    if (
        type(image) is not dict
        or type(image.get("source_sha256")) is not str
        or not _HEX.fullmatch(image["source_sha256"])
        or type(image.get("image_id")) is not str
        or not _IMAGE_ID.fullmatch(image["image_id"])
    ):
        raise ExtractorError("document_extractor_image_invalid")
    container = (
        "depositarai-extract-" + uuid.uuid4().hex
        if container_name is None
        else container_name
    )
    _helper_name(container)
    raw = _input_bytes(path)
    digest = hashlib.sha256(raw).hexdigest()
    with _client() as prefix:
        identity = _image_identity(
            _inspect(prefix, image["image_id"], runner), image["source_sha256"]
        )
        if identity != image:
            raise ExtractorError("document_extractor_image_invalid")
        with tempfile.TemporaryDirectory(
            prefix="depositarai-extractor-input-"
        ) as name:
            snapshot = Path(name) / ("resource." + expected_format.lower())
            snapshot.write_bytes(raw)
            snapshot.chmod(0o600)
            command = prefix + [
                "run",
                "--pull",
                "never",
                "--rm",
                "--name",
                container,
                "--runtime",
                "runc",
                "--network",
                "none",
                "--read-only",
                "--hostname",
                "resource-extract",
                "--add-host",
                "resource-extract:127.0.0.1",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--user",
                f"{uid}:{gid}",
                "--cpus",
                "2",
                "--memory",
                "2g",
                "--pids-limit",
                "96",
                "--tmpfs",
                "/tmp:rw,nosuid,nodev,size=128m,mode=1777",
                "--env",
                "CUDA_VISIBLE_DEVICES=-1",
                "--env",
                "NVIDIA_VISIBLE_DEVICES=void",
                "--mount",
                f"type=bind,src={snapshot},dst=/input/{snapshot.name},readonly",
                image["image_id"],
                expected_format,
                "/input/" + snapshot.name,
                encoding,
                header_policy,
            ]
            try:
                result = _call(command, timeout=40, runner=runner)
                if result.returncode:
                    raise ExtractorError("document_extractor_command_failed")
                try:
                    report = validate_report(
                        strict_json(result.stdout),
                        expected_format=expected_format,
                        header_policy=header_policy,
                    )
                except (ValueError, TypeError, UnicodeError, RecursionError):
                    raise ExtractorError(
                        "document_extractor_report_invalid"
                    ) from None
                if report["input_sha256"] != digest:
                    raise ExtractorError("document_extractor_input_changed")
                return report
            finally:
                _cleanup(prefix, container, runner)
