"""Stage pinned Ollama blobs, or copy and verify the two API models.

Fetch uses checked-in manifests and a local scope GGUF, and can resume in a
private staging directory.
Copy requires a new destination and records the verified model inventory.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import http.client
import io
import json
import os
import re
import secrets
import socket
import stat
import sys
import time
from concurrent.futures import Future
from contextlib import contextmanager, suppress
from pathlib import Path
from threading import Thread, Timer
from urllib.parse import urljoin, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import search_model_source  # noqa: E402
from search.catalog import embedding  # noqa: E402
from search.model_policy import (  # noqa: E402
    PLANNER_MODEL,
    PLANNER_MODEL_DIGEST,
    SCOPE_MODEL,
    SCOPE_MODEL_DIGEST,
    SCOPE_WEIGHTS_DIGEST,
)
from search.operations.shared import private_io  # noqa: E402
from search.operations.shared.bounded_http import (  # noqa: E402
    AbortableConnection,
)
from search.serialization import strict_json  # noqa: E402

PINS = {SCOPE_MODEL: SCOPE_MODEL_DIGEST, PLANNER_MODEL: PLANNER_MODEL_DIGEST}
RECEIPT = "verified-models.json"
PINNED_MANIFESTS = ROOT / "deploy/models/ollama"
SCOPE_BASE_REGISTRY_MODEL = "ministral-3:8b-instruct-2512-q4_K_M"
REGISTRY = "registry.ollama.ai"
BLOB_HOSTS = {
    REGISTRY,
    "dd20bb891979d25aebc8bec07b2b3bbc.r2.cloudflarestorage.com",
}
REDIRECTS = {301, 302, 303, 307, 308}
SOCKET_TIMEOUT = 30
BLOB_TIMEOUT = 2 * 60 * 60
FETCH_ATTEMPTS = 3


class BlobTransportError(OSError):
    """A retryable failure opening or reading a registry response."""


def directory(path):
    path = Path(path)
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError("use an absolute path without symlink components")
    if not path.is_dir():
        raise ValueError("directory does not exist")
    return path


def checked_file(path, expected, size=None, output=None):
    # Reject symlink ancestors as well as the leaf. Runtime roots are private,
    # operator-owned directories; a hostile root operator is outside this
    # scope.
    directory(path.parent)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    digest = hashlib.sha256()
    with os.fdopen(fd, "rb") as source:
        before = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            # Existing Ollama downloads may be root-owned, read-only to us.
            or before.st_uid not in {0, os.getuid()}
            or before.st_mode & 0o022
            or (size is not None and before.st_size != size)
        ):
            raise ValueError("unsafe source file or size mismatch")
        for block in iter(lambda: source.read(4 * 1024 * 1024), b""):
            digest.update(block)
            if output is not None:
                output.write(block)
        after = os.fstat(source.fileno())
        named = os.stat(path, follow_symlinks=False)
        if search_model_source._file_identity(
            before
        ) != search_model_source._file_identity(
            after
        ) or search_model_source._file_identity(
            after
        ) != search_model_source._file_identity(named):
            raise ValueError("source changed during reading")
    if digest.hexdigest() != expected:
        raise ValueError("model artifact digest mismatch")
    return before.st_size


def verified_bytes(path, expected, *, max_bytes=128 * 1024):
    """Return the same bounded bytes which passed descriptor and hash
    checks.
    """
    size = path.lstat().st_size
    if not 1 <= size <= max_bytes:
        raise ValueError("verified file size is invalid")
    output = io.BytesIO()
    checked_file(path, expected, size, output=output)
    return output.getvalue()


def _model_path(model):
    return model.replace(":", "/")


def _manifest_path(model):
    return f"manifests/{REGISTRY}/library/{_model_path(model)}"


def embedding_manifest_paths(model):
    return (
        _manifest_path(model),
        f"manifests-v2/ollama.com/library/{_model_path(model)}",
    )


def _blob_records(raw):
    value = strict_json(raw)
    for descriptor in [value["config"], *value["layers"]]:
        digest, count = descriptor["digest"], descriptor["size"]
        if (
            not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
            or type(count) is not int
            or not 0 < count <= 32 * 1024**3
        ):
            raise ValueError("invalid artifact descriptor")
        yield (
            "blobs/" + digest.replace(":", "-"),
            {
                "sha256": digest.removeprefix("sha256:"),
                "bytes": count,
            },
        )


def _add_blob(files, name, record):
    if files.setdefault(name, record) != record:
        raise ValueError("conflicting blob descriptor")


def plan(source):
    source = directory(source)
    files = {}
    for model, expected in PINS.items():
        relative = _manifest_path(model)
        raw = verified_bytes(source / relative, expected)
        files[relative] = {"sha256": expected, "bytes": len(raw)}
        for name, record in _blob_records(raw):
            _add_blob(files, name, record)
    return files


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("registry download deadline expired")
    return remaining


def _registry_addresses(host, port, deadline):
    _remaining(deadline)
    result = Future()

    def resolve():
        try:
            result.set_result(
                socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            )
        except Exception as error:
            result.set_exception(error)

    # A stalled system resolver must not hold the caller past the deadline.
    Thread(target=resolve, daemon=True).start()
    return result.result(timeout=_remaining(deadline))


class _RegistryConnection(AbortableConnection, http.client.HTTPSConnection):
    def __init__(self, host, deadline):
        super().__init__(host)
        self.deadline = deadline
        self._init_abortable()

    def _connect_tcp(self):
        addresses = _registry_addresses(self.host, self.port, self.deadline)
        error = OSError("registry has no usable address")
        for family, kind, protocol, _, address in addresses:
            timeout = min(SOCKET_TIMEOUT, _remaining(self.deadline))
            channel = socket.socket(family, kind, protocol)
            try:
                channel.settimeout(timeout)
                self._publish_channel(channel)
                channel.connect(address)
                return channel
            except OSError as failure:
                channel.close()
                error = failure
        raise error

    def connect(self):
        with self._connect_tcp() as raw:
            channel = self._context.wrap_socket(
                raw, server_hostname=self.host, do_handshake_on_connect=False
            )
            self._publish_channel(channel)
            channel.settimeout(min(SOCKET_TIMEOUT, _remaining(self.deadline)))
            channel.do_handshake()


def _open_registry_response(connection, target, deadline):
    try:
        connection.connect()
        channel = connection.sock
        channel.settimeout(min(SOCKET_TIMEOUT, _remaining(deadline)))
        connection.request(
            "GET", target, headers={"Accept-Encoding": "identity"}
        )
        channel.settimeout(min(SOCKET_TIMEOUT, _remaining(deadline)))
        # getresponse() can clear connection.sock on a Connection: close.
        return connection.getresponse(), channel
    except (OSError, http.client.HTTPException):
        _remaining(deadline)
        raise BlobTransportError("registry connection failed") from None


@contextmanager
def _registry_response(host, target, deadline):
    connection = _RegistryConnection(host, deadline)
    # Header and chunk framing reads may loop internally on a slow drip.
    watchdog = Timer(_remaining(deadline), connection.abort)
    watchdog.daemon = True
    watchdog.start()
    try:
        response, channel = _open_registry_response(
            connection, target, deadline
        )
        with response:
            _remaining(deadline)
            yield response, channel
    finally:
        watchdog.cancel()
        watchdog.join()
        connection.finish()


@contextmanager
def _registry_blob(model, digest, deadline):
    name, _, _ = model.partition(":")
    url = f"https://{REGISTRY}/v2/library/{name}/blobs/sha256:{digest}"
    for _ in range(4):
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.netloc not in BLOB_HOSTS:
            raise ValueError(
                "registry redirect is outside the HTTPS allowlist"
            )
        target = parts.path + (f"?{parts.query}" if parts.query else "")
        with _registry_response(parts.netloc, target, deadline) as (
            response,
            channel,
        ):
            if response.status == 200:
                yield response, channel
                return
            if response.status in {408, 429} or 500 <= response.status <= 599:
                raise BlobTransportError(f"registry HTTP {response.status}")
            location = response.getheader("Location")
            if response.status not in REDIRECTS or not location:
                raise ValueError(f"registry HTTP {response.status}")
            url = urljoin(url, location)
    raise ValueError("too many registry redirects")


def _read_registry_block(response, channel, size, deadline):
    try:
        channel.settimeout(min(SOCKET_TIMEOUT, _remaining(deadline)))
        return response.read1(size)
    except (OSError, http.client.HTTPException):
        _remaining(deadline)
        raise BlobTransportError("registry read failed") from None


def _stream_blob(open_blob, model, item, output, deadline):
    expected = item["bytes"]
    digest = hashlib.sha256()
    count = 0
    _remaining(deadline)
    with open_blob(model, item["sha256"], deadline) as (response, channel):
        while not response.isclosed():
            block = _read_registry_block(
                response,
                channel,
                min(1024 * 1024, expected - count + 1),
                deadline,
            )
            if not block:
                break
            count += len(block)
            if count > expected:
                raise ValueError("registry blob size mismatch")
            digest.update(block)
            output.write(block)
    _remaining(deadline)
    if count != expected:
        raise ValueError("registry blob size mismatch")
    if digest.hexdigest() != item["sha256"]:
        raise ValueError("registry blob digest mismatch")


def _publish_stage_file(parent, leaf, descriptor):
    # Link the verified inode even if the temporary name has been replaced.
    # linkat follows this kernel-owned FD path and fails if leaf exists.
    try:
        os.link(
            f"/proc/self/fd/{descriptor}",
            leaf,
            dst_dir_fd=parent,
            follow_symlinks=True,
        )
    except FileExistsError:
        raise FileExistsError(
            "staging destination appeared during fetch"
        ) from None
    if not os.path.samestat(
        os.fstat(descriptor), os.lstat(leaf, dir_fd=parent)
    ):
        raise ValueError("staging destination changed during fetch")


def _stage_file(root, relative, item, write, *, deadline=None):
    parent, leaf = root.relative_parent(relative, private=True, create=True)
    try:
        checked_file(root.root / relative, item["sha256"], item["bytes"])
    except FileNotFoundError:
        pass
    else:
        print("reused", relative, item["bytes"], flush=True)
        return
    temporary = ".fetch-" + secrets.token_hex(16)
    descriptor = os.open(
        temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400, dir_fd=parent
    )
    try:
        with os.fdopen(descriptor, "wb") as output:
            write(output)
            output.flush()
            os.fsync(output.fileno())
            root.verify()
            if deadline is not None:
                _remaining(deadline)
            _publish_stage_file(parent, leaf, output.fileno())
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=parent)
    os.fsync(parent)
    print("fetched", relative, item["bytes"], flush=True)


def _fetch_blob(root, relative, model, item, open_blob):
    deadline = time.monotonic() + BLOB_TIMEOUT
    for attempt in range(1, FETCH_ATTEMPTS + 1):
        try:
            _stage_file(
                root,
                relative,
                item,
                lambda output: _stream_blob(
                    open_blob, model, item, output, deadline
                ),
                deadline=deadline,
            )
            return
        except BlobTransportError:
            if attempt == FETCH_ATTEMPTS:
                raise
            time.sleep(min(attempt, _remaining(deadline)))


def _stage_local_blob(root, name, item, source):
    _stage_file(
        root,
        name,
        item,
        lambda output: checked_file(
            source, item["sha256"], item["bytes"], output
        ),
    )


def import_embedding(source, destination, *, c1=False):
    """Stage the local Q8_0 GGUF under the pinned Ollama model identity."""
    model, expected = embedding.MODEL, embedding.MODEL_DIGEST
    pins = PINNED_MANIFESTS / _model_path(model)
    pin_file = pins.with_suffix(".json")
    weights_digest = embedding.WEIGHTS_DIGEST
    if c1:
        pin_file = pins.with_name("270m-q8-c1.json")
        expected = embedding.C1_MODEL_DIGEST
        weights_digest = embedding.C1_WEIGHTS_DIGEST
    raw = verified_bytes(pin_file, expected)
    manifest = {"sha256": expected, "bytes": len(raw)}
    blobs = dict(_blob_records(raw))
    config, weights, params = blobs
    if weights != "blobs/sha256-" + weights_digest:
        raise ValueError("embedding weights pin mismatch")
    sources = {
        config: pins.parent / "config.json",
        weights: source,
        params: pins.parent / "params.json",
    }
    with search_model_source.open_private_root(destination) as root:
        fcntl.flock(root.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for name, item in blobs.items():
            _stage_local_blob(root, name, item, sources[name])
        manifests = dict.fromkeys(embedding_manifest_paths(model), manifest)
        for name, item in manifests.items():
            _stage_file(root, name, item, lambda output: output.write(raw))
    return {"models": {model: expected}, "files": blobs | manifests}


def _scope_blob_sources(path, records, source):
    if source is None:
        raise ValueError("API model fetch requires --source LOCAL_SCOPE_GGUF")
    config = next(iter(records))
    weights = "blobs/sha256-" + SCOPE_WEIGHTS_DIGEST
    if weights not in records:
        raise ValueError("scope weights pin mismatch")
    return {config: path.with_suffix(".config.json"), weights: source}


def fetch(destination, *, source=None, open_blob=_registry_blob):
    """Stage a model set from verified manifests and blobs."""
    pins = PINS
    manifests, blobs, blob_models, local_files = {}, {}, {}, {}
    for model, expected in pins.items():
        path = PINNED_MANIFESTS / (_model_path(model) + ".json")
        raw = verified_bytes(path, expected)
        manifests[_manifest_path(model)] = (
            raw,
            {"sha256": expected, "bytes": len(raw)},
        )
        records = dict(_blob_records(raw))
        registry_model = model
        if model == SCOPE_MODEL:
            local_files.update(_scope_blob_sources(path, records, source))
            registry_model = SCOPE_BASE_REGISTRY_MODEL
        for name, record in records.items():
            _add_blob(blobs, name, record)
            blob_models.setdefault(name, registry_model)
    with search_model_source.open_private_root(destination) as root:
        fcntl.flock(root.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for name, record in blobs.items():
            if name in local_files:
                _stage_local_blob(root, name, record, local_files[name])
            else:
                _fetch_blob(root, name, blob_models[name], record, open_blob)
        for name, (raw, record) in manifests.items():
            _stage_file(root, name, record, lambda output: output.write(raw))
    manifest_records = {
        name: record for name, (_, record) in manifests.items()
    }
    return {"models": pins, "files": blobs | manifest_records}


def _verify_inventory(root, expected):
    root.verify()
    for relative, names in expected.items():
        with os.scandir(root.directory_fds[relative]) as entries:
            observed = set()
            for entry in entries:
                if entry.name not in names:
                    raise ValueError(
                        "unexpected model-store files or directories"
                    )
                observed.add(entry.name)
        if observed != names:
            raise ValueError("incomplete model-store directory")
    root.verify()


def verify(destination):
    destination = directory(destination)
    with search_model_source.open_private_root(destination) as root:
        receipt_info = os.stat(RECEIPT, dir_fd=root.fd, follow_symlinks=False)
        raw_receipt = private_io.read_file(
            root.fd, RECEIPT, mode=0o400, max_bytes=128 * 1024
        )
        receipt = strict_json(raw_receipt)
        files = plan(destination)
        if receipt != {"schema": 1, "models": PINS, "files": files}:
            raise ValueError("incomplete or mismatched model receipt")
        expected = {}
        for relative in (*files, RECEIPT):
            root.relative_parent(relative, private=True)
            parts = Path(relative).parts
            for index, name in enumerate(parts):
                expected.setdefault("/".join(parts[:index]), set()).add(name)
        _verify_inventory(root, expected)
        for name, item in files.items():
            root.verify()
            checked_file(destination / name, item["sha256"], item["bytes"])
        _verify_inventory(root, expected)
        if private_io.read_file(
            root.fd, RECEIPT, mode=0o400, max_bytes=128 * 1024
        ) != raw_receipt or search_model_source._file_identity(
            os.stat(RECEIPT, dir_fd=root.fd, follow_symlinks=False)
        ) != search_model_source._file_identity(receipt_info):
            raise ValueError("model destination receipt changed")
        root.verify()
        return receipt


def prepare(source, destination):
    source = directory(source)
    destination = Path(destination)
    parent = directory(destination.parent)
    info = parent.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("destination parent must be operator-owned mode 0700")
    if (
        destination in (ROOT, Path.home(), Path("/"))
        or destination.exists()
        or destination.is_symlink()
    ):
        raise ValueError("use a new dedicated model directory")
    files = plan(source)
    with search_model_source.create_private_root(
        parent, destination.name
    ) as root:
        # Pre-create/validate every parent before copying multi-GB artifacts.
        parents = {
            name: root.relative_parent(name, private=True, create=True)
            for name in sorted(files)
        }
        # Blobs first, manifests last. Only completed copies have a
        # verification
        # receipt; callers must verify before switching any service to this
        # store.
        for name in sorted(files):
            item = files[name]
            target = destination / name
            parent_fd, leaf = parents[name]
            root.verify()
            fd = os.open(
                leaf,
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | os.O_NOFOLLOW
                | os.O_NONBLOCK,
                0o400,
                dir_fd=parent_fd,
            )
            with os.fdopen(fd, "wb") as output:
                checked_file(
                    source / name, item["sha256"], item["bytes"], output
                )
                output.flush()
                os.fsync(output.fileno())
                opened = os.fstat(output.fileno())
                named = os.stat(leaf, dir_fd=parent_fd, follow_symlinks=False)
                if search_model_source._file_identity(
                    opened
                ) != search_model_source._file_identity(named):
                    raise ValueError("model destination file changed")
            os.fsync(parent_fd)
            root.verify()
            checked_file(target, item["sha256"], item["bytes"])
            print("verified", name, item["bytes"], flush=True)
        receipt = {"schema": 1, "models": PINS, "files": files}
        raw_receipt = (json.dumps(receipt, indent=2) + "\n").encode("utf-8")
        root.verify()
        fd = os.open(
            RECEIPT,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | os.O_NOFOLLOW
            | os.O_NONBLOCK,
            0o400,
            dir_fd=root.fd,
        )
        with os.fdopen(fd, "wb") as output:
            output.write(raw_receipt)
            output.flush()
            os.fsync(output.fileno())
            opened = os.fstat(output.fileno())
            named = os.stat(RECEIPT, dir_fd=root.fd, follow_symlinks=False)
            if search_model_source._file_identity(
                opened
            ) != search_model_source._file_identity(named):
                raise ValueError("model destination receipt changed")
        os.fsync(root.fd)
        root.verify()
        if (
            private_io.read_file(
                root.fd, RECEIPT, mode=0o400, max_bytes=128 * 1024
            )
            != raw_receipt
        ):
            raise ValueError("model destination receipt changed")
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("fetch", "copy", "verify"))
    parser.add_argument("--source", type=Path)
    parser.add_argument("--destination", required=True, type=Path)
    parser.add_argument(
        "--model-set", choices=("api", "embedding", "embedding-c1")
    )
    args = parser.parse_args()
    if args.model_set is not None and args.action != "fetch":
        parser.error("--model-set is only for fetch")
    if args.action == "copy":
        if args.source is None:
            parser.error("copy requires --source")
        receipt = prepare(args.source, args.destination)
    elif args.action == "fetch":
        embed = args.model_set in {"embedding", "embedding-c1"}
        if embed and args.source is None:
            parser.error("--model-set embedding requires --source LOCAL_GGUF")
        try:
            receipt = (
                import_embedding(
                    args.source,
                    args.destination,
                    c1=args.model_set == "embedding-c1",
                )
                if embed
                else fetch(args.destination, source=args.source)
            )
        except (OSError, ValueError) as error:
            parser.exit(1, f"fetch failed: {error}\n")
    else:
        receipt = verify(args.destination)
    print(
        json.dumps(
            {
                "models": receipt["models"],
                "files": len(receipt["files"]),
                "bytes": sum(v["bytes"] for v in receipt["files"].values()),
            }
        )
    )


if __name__ == "__main__":
    main()
