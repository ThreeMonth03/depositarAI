"""Persist bounded trace turns under one private operator root."""

import logging
import os
import time
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from depositarai import private_io
from depositarai.serialization import strict_json

from . import files
from .contract import (
    OverviewUpdate,
    TraceMarker,
    validate_event,
)
from .limits import MAXIMA, TraceLimits

UNREADABLE = (OSError, ValueError, TypeError, KeyError, RecursionError)


def _accepts_overview(event: Mapping[str, Any], update: Mapping[str, Any]):
    return (
        event["overview"]["reason"] == "not_requested"
        and event["epoch"] == update["epoch"]
        and event["request_id"] == update["request_id"]
        and event["output"]["status"] == "ok"
    )


def _complete(
    manifest: Mapping[str, Any], events: list[dict[str, Any]]
) -> bool:
    """Require the same nonempty, uninterrupted evidence at seal and export."""
    actual = [event["turn"] for event in events]
    return (
        bool(actual)
        and actual == manifest["turns"]
        and actual == list(range(1, len(actual) + 1))
        and not manifest["gaps"]
        and all(event["capture"]["complete"] for event in events)
    )


# Remove after 2027-03-31: rollback needs the original manifest to
# prune at expires_at rather than a full lifetime after the last write.
def _manifest_bytes(manifest: dict[str, Any]):
    value = manifest.copy()
    # The first name of shared_search_id. These are searches that visitors
    # share, not tests.
    value["test_session_id"] = value.pop("shared_search_id")
    return private_io.canonical(value)


class TraceStore:
    def __init__(
        self,
        root: Path,
        limits: TraceLimits | None = None,
        *,
        clock: Callable[[], float] = time.time,
    ):
        self.root = Path(root)
        self.limits = limits or TraceLimits()
        self.clock = clock
        self.generation = uuid.uuid4().hex

    def _root(self):
        return files.locked_root(self.root, MAXIMA["max_sessions"])

    def _manifest(self, identifier: str):
        now = self.clock()
        return {
            "trace_version": 1,
            "shared_search_id": identifier,
            "created_at": now,
            "expires_at": now + self.limits.ttl_seconds,
            "turns": [],
            "gaps": [],
            "sealed": False,
            "writer_id": self.generation,
        }

    def _read(self, fd: int, identifier: str):
        owned = files.recover_and_inventory(
            fd, self.limits.max_turns, self.limits.max_event_bytes
        )
        manifest = files.read_manifest(fd, identifier, self.limits.max_turns)
        if manifest["expires_at"] <= self.clock():
            raise ValueError("trace_expired")
        if ".unsealed.json" in owned:
            marker = strict_json(
                private_io.read_file(
                    fd,
                    ".unsealed.json",
                    mode=0o600,
                    max_bytes=files.MANIFEST_BYTES,
                )
            )
            if TraceMarker.model_validate(marker).model_dump() != self._marker(
                manifest
            ):
                raise ValueError("trace_marker_invalid")
        return manifest, owned

    def _marker(self, manifest: Mapping[str, Any]):
        return {
            key: manifest[key]
            for key in ("trace_version", "shared_search_id", "writer_id")
        }

    def _unseal(
        self,
        fd: int,
        manifest: Mapping[str, Any],
        owned: Mapping[str, os.stat_result],
    ):
        if ".unsealed.json" not in owned:
            private_io.write_json(
                fd,
                ".unsealed.json",
                self._marker(manifest),
                max_bytes=files.MANIFEST_BYTES,
            )

    def _usage(self, root: int):
        total, count = 0, 0
        for identifier in files.names(root, MAXIMA["max_sessions"] + 1):
            if identifier == ".trace.lock":
                continue
            with files.child(root, identifier) as fd:
                owned = files.recover_and_inventory(fd)
                total += sum(info.st_size for info in owned.values())
            count += 1
        return total, count

    def _ensure(self, root: int, identifier: str, *, first: bool):
        try:
            with files.child(root, identifier):
                pass
        except FileNotFoundError:
            # Under the same lock as delete, only the first turn may
            # start a record. A continuation must never recreate one.
            if not first:
                return "revoked"
            total, count = self._usage(root)
            if count >= self.limits.max_sessions:
                return "session_limit"
            manifest = self._manifest(identifier)
            raw = _manifest_bytes(manifest)
            size = len(raw)
            size += len(private_io.canonical(self._marker(manifest)))
            if size > self.limits.max_session_bytes:
                return "session_limit"
            if total + size > self.limits.max_total_bytes:
                return "total_limit"
            with files.child(root, identifier, create=True) as fd:
                private_io.write_file(
                    fd,
                    "manifest.json",
                    raw,
                    max_bytes=files.MANIFEST_BYTES,
                )
                self._unseal(fd, manifest, {})
        return "ready"

    def append(
        self,
        value: Mapping[str, Any],
        *,
        allowed: Callable[[], bool] = lambda: True,
    ):
        """Publish one event only if its fence is still admitted.

        The worker calls ``allowed`` before entering publication. A concurrent
        withdrawal treats an already-entered publication as in flight and
        removes it before acknowledging completed deletion.
        """
        event = validate_event(value)
        raw = private_io.canonical(event)
        if len(raw) > self.limits.max_event_bytes:
            return "oversize"
        with self._root() as root:
            status = self._ensure(
                root, event["shared_search_id"], first=event["turn"] == 1
            )
            if status != "ready":
                return status
            return self._append(root, event, raw, allowed)

    def _append(
        self,
        root: int,
        event: Mapping[str, Any],
        raw: bytes,
        allowed: Callable[[], bool],
    ):
        identifier = event["shared_search_id"]
        with files.child(root, identifier) as fd:
            manifest, owned = self._read(fd, identifier)
            if manifest["writer_id"] != self.generation:
                return "incomplete"
            if event["turn"] in manifest["turns"]:
                return "incomplete"
            if len(manifest["turns"]) >= self.limits.max_turns:
                return "session_limit"
            updated = dict(
                manifest,
                sealed=False,
                turns=sorted(manifest["turns"] + [event["turn"]]),
            )
            encoded = _manifest_bytes(updated)
            delta = len(raw) + len(encoded)
            delta -= owned["manifest.json"].st_size
            if ".unsealed.json" not in owned:
                delta += len(private_io.canonical(self._marker(manifest)))
            capacity = self._capacity(root, owned, delta)
            if capacity:
                return capacity
            if not allowed():
                return "revoked"
            self._unseal(fd, manifest, owned)
            private_io.write_file(
                fd,
                f"turn-{event['turn']:03d}.json",
                raw,
                max_bytes=self.limits.max_event_bytes,
            )
            private_io.write_file(
                fd,
                "manifest.json",
                encoded,
                replace=True,
                max_bytes=files.MANIFEST_BYTES,
            )
        return "captured"

    def _capacity(
        self, root: int, owned: Mapping[str, os.stat_result], delta: int
    ):
        session_bytes = sum(info.st_size for info in owned.values())
        if session_bytes + delta > self.limits.max_session_bytes:
            return "session_limit"
        total, _ = self._usage(root)
        if total + delta > self.limits.max_total_bytes:
            return "total_limit"
        return None

    def attach_overview(
        self,
        value: Mapping[str, Any],
        *,
        allowed: Callable[[], bool] = lambda: True,
    ):
        """Atomically attach an overview to its consented turn."""
        update = OverviewUpdate.model_validate(value).model_dump()
        identifier = update["shared_search_id"]
        try:
            with self._root() as root, files.child(root, identifier) as fd:
                manifest, owned = self._read(fd, identifier)
                return self._attach_overview(
                    root, fd, manifest, owned, update, allowed
                )
        except FileNotFoundError:
            return "incomplete"

    def _attach_overview(
        self,
        root: int,
        fd: int,
        manifest: Mapping[str, Any],
        owned: Mapping[str, os.stat_result],
        update: Mapping[str, Any],
        allowed: Callable[[], bool],
    ):
        name = f"turn-{update['turn']:03d}.json"
        if (
            manifest["writer_id"] != self.generation
            or update["turn"] not in manifest["turns"]
            or name not in owned
        ):
            return "incomplete"
        event = self._event_file(fd, manifest["shared_search_id"], name)
        if not _accepts_overview(event, update):
            return "incomplete"
        event["overview"] = update["overview_update"]
        raw = private_io.canonical(event)
        if len(raw) > self.limits.max_event_bytes:
            return "oversize"
        delta = len(raw) - owned[name].st_size
        if ".unsealed.json" not in owned:
            delta += len(private_io.canonical(self._marker(manifest)))
        capacity = self._capacity(root, owned, delta)
        if capacity:
            return capacity
        if not allowed():
            return "revoked"
        self._unseal(fd, manifest, owned)
        private_io.write_file(
            fd, name, raw, replace=True, max_bytes=self.limits.max_event_bytes
        )
        return "captured"

    def gap(
        self, identifier: str, turn: int, status: str, *, first: bool = True
    ):
        files.session_id(identifier)
        if status == "revoked":
            return
        with self._root() as root:
            admission = self._ensure(
                root, identifier, first=first and turn == 1
            )
            if admission == "revoked":
                return
            if admission != "ready":
                raise ValueError("trace_gap_capacity")
            with files.child(root, identifier) as fd:
                manifest, owned = self._read(fd, identifier)
                if manifest["writer_id"] != self.generation:
                    raise ValueError("trace_writer_generation_changed")
                gaps = {row["turn"]: row for row in manifest["gaps"]}
                # Clamp direct store writes before validating the manifest.
                gaps[min(turn, 100)] = {
                    "turn": min(turn, 100),
                    "status": status,
                }
                updated = dict(
                    manifest,
                    sealed=False,
                    gaps=[gaps[n] for n in sorted(gaps)],
                )
                files._gaps(updated["gaps"])
                encoded = _manifest_bytes(updated)
                delta = len(encoded)
                delta -= owned["manifest.json"].st_size
                if ".unsealed.json" not in owned:
                    delta += len(private_io.canonical(self._marker(manifest)))
                total, _ = self._usage(root)
                current = sum(info.st_size for info in owned.values())
                if (
                    current + delta > self.limits.max_session_bytes
                    or total + delta > self.limits.max_total_bytes
                ):
                    raise ValueError("trace_gap_capacity")
                self._unseal(fd, manifest, owned)
                private_io.write_file(
                    fd,
                    "manifest.json",
                    encoded,
                    replace=True,
                    max_bytes=files.MANIFEST_BYTES,
                )

    def _events(
        self, fd: int, identifier: str, owned: Mapping[str, os.stat_result]
    ):
        events = []
        for name in sorted(owned):
            if name in {"manifest.json", ".unsealed.json"}:
                continue
            events.append(self._event_file(fd, identifier, name))
        return events

    def _event_file(self, fd: int, identifier: str, name: str):
        raw = private_io.read_file(
            fd, name, mode=0o600, max_bytes=self.limits.max_event_bytes
        )
        event = validate_event(strict_json(raw))
        if (
            event["shared_search_id"] != identifier
            or name != f"turn-{event['turn']:03d}.json"
        ):
            raise ValueError("trace_event_identity_invalid")
        return event

    def export(self, identifier: str):
        """Read raw turns, retaining explicit gaps without truncation."""
        files.session_id(identifier)
        with self._root() as root, files.child(root, identifier) as fd:
            manifest, owned = self._read(fd, identifier)
            events = self._events(fd, identifier, owned)
            complete = (
                manifest["sealed"]
                and ".unsealed.json" not in owned
                and _complete(manifest, events)
            )
            return {
                "trace_version": 1,
                "manifest": manifest,
                "complete": complete,
                "events": events,
            }

    def seal(
        self, identifier: str, *, allowed: Callable[[], bool] = lambda: True
    ):
        """Seal a drained session owned by this writer generation."""
        with self._root() as root, files.child(root, identifier) as fd:
            manifest, owned = self._read(fd, identifier)
            events = self._events(fd, identifier, owned)
            if manifest["writer_id"] != self.generation or not _complete(
                manifest, events
            ):
                return False
            if not allowed():
                return False
            private_io.write_file(
                fd,
                "manifest.json",
                _manifest_bytes(dict(manifest, sealed=True)),
                replace=True,
                max_bytes=files.MANIFEST_BYTES,
            )
            if not allowed():
                return False
            # This final publication starts only while the caller's fence is
            # admitted. An already-entered unlink cannot be cancelled.
            if ".unsealed.json" in owned:
                os.unlink(".unsealed.json", dir_fd=fd)
                os.fsync(fd)
        return True

    def inspect(self, identifier: str | None = None):
        if identifier is not None:
            identifiers = [files.session_id(identifier)]
        else:
            with self._root() as root:
                identifiers = sorted(
                    name
                    for name in files.names(root, MAXIMA["max_sessions"] + 1)
                    if name != ".trace.lock"
                )
        rows = []
        skipped = 0
        for name in identifiers:
            try:
                value = self.export(name)
            except ValidationError:
                # A newer writer can have added fields to any turn.
                # Never show a partial record or log private field values.
                if identifier is not None:
                    raise
                skipped += 1
                continue
            rows.append(
                {
                    "shared_search_id": name,
                    "turns": len(value["events"]),
                    "complete": value["complete"],
                    "expires_at": value["manifest"]["expires_at"],
                    "gaps": value["manifest"]["gaps"],
                }
            )
        if skipped:
            logging.getLogger(__name__).warning(
                "trace_inspect_skipped count=%d", skipped
            )
        return rows

    def delete(self, identifier: str):
        """Delete owned session files using inode-pinned unlink."""
        files.session_id(identifier)
        with self._root() as root:
            try:
                os.stat(identifier, dir_fd=root, follow_symlinks=False)
            except FileNotFoundError:
                return False
            return self._remove(root, identifier, expired_only=False)

    def _expires_at(self, fd: int, identifier: str):
        try:
            return files.read_manifest(fd, identifier)["expires_at"]
        except UNREADABLE:
            # The last change of the folder counts instead.
            return os.fstat(fd).st_mtime + self.limits.ttl_seconds

    def _remove(self, root: int, identifier: str, *, expired_only: bool):
        with files.child(root, identifier) as fd:
            owned = files.recover_and_inventory(fd)
            if (
                expired_only
                and owned
                and self._expires_at(fd, identifier) > self.clock()
            ):
                return False
            identity = private_io.directory_identity(os.fstat(fd))
        files.remove_session(root, identifier, owned, identity)
        return True

    def prune(self):
        removed = skipped = 0
        with (
            files.locked_root(
                self.root, self.limits.max_sessions, verify_names=False
            ) as root,
            os.scandir(root) as entries,
        ):
            # The admission cap must not block recovery of an oversized root.
            for entry in entries:
                name = entry.name
                if name == ".trace.lock":
                    continue
                try:
                    removed += self._remove(root, name, expired_only=True)
                except UNREADABLE:
                    skipped += 1
        if skipped:
            logging.getLogger(__name__).warning(
                "trace_prune_skipped count=%d", skipped
            )
        return removed
