"""Retire staged image sources that no product record names.

``build-images`` keeps each revision's source and three receipts under
``image-builds/`` and refuses a new revision once it holds
``staging.MAX_SOURCE_SLOTS`` of them. Every reader of that evidence takes
its revision from a record in the same state root:

- ``image-candidate.json``: the latest build, which starts, gateway
  preparation and activation, packaging and the shared provider read
  (``read_completed_images``);
- ``active.json``: the routed release, whose own build a release started
  beside it reads (``release.peer``);
- release slots, gateway bindings and ``release-candidate.json``: a
  running release, including the previous release kept for rollback, whose
  own build a switch back reads (``read_completed_images(own=True)``);
- inference slots and ``inference-candidate.json``: the original build of
  an inference, which application-only upgrades keep using even when it is
  older than the application (``read_completed_images_at_revision``).

A source that none of these records names has no reader. Retirement moves
it with its receipts under ``retired-images/NNNN/`` and deletes nothing.
The caller holds the product lock. Retirement refuses while an operation
is interrupted, a gateway switch is open or the shared provider owns the
state, and whenever a source or record is ambiguous; it then moves nothing.
"""

from __future__ import annotations

from contextlib import ExitStack
import os
import re
import stat

from search.operations.config import ProductConfig
from search.operations.deployment import inference, teardown
from search.operations.deployment.gateway import bindings
from search.operations.deployment.release import controller as release
from search.operations.deployment.transition import enrollment
from search.operations.shared import private_io
from search.operations.state import StateStore, operation_receipts
from . import build, staging


PARENT = "image-builds"
# Beside ``retired/``, not in it: older operator checkouts allocate
# ``retired/`` indexes from a fixed set of kinds, and their stop and switch
# commands must keep working after a rollback to them.
RETIRED = "retired-images"
ENTRY = re.compile(r"[0-9]{4}\Z")
MAX_RETIRED = 9999
KIND = "images"
SEAL = "retired.json"
REVISION = re.compile(r"[0-9a-f]{40}\Z")
# One source's entries in move order. The stage intent leaves first, so
# build-images refuses the revision as partial until an interrupted
# retirement is finished, and no prefix of the order is a whole source.
ORDER = ("stage-started", "image-complete", "stage-complete", "source")
COMPLETE = frozenset(ORDER)
# A source whose image build failed; build-images would reuse it.
STAGED = COMPLETE - {"image-complete"}
# State-root records that name one build.
ROOT_RECORDS = (
    "image-candidate.json",
    "active.json",
    "release-candidate.json",
    "inference-candidate.json",
)
# Slot directories and their records; the first is written first.
SLOT_PARENTS = (
    ("releases", release.SLOT, ("started.json", "complete.json")),
    ("inference", inference.SLOT, ("started.json", "complete.json")),
)
BINDING_RECORDS = ("intent.json", "prepared.json")

# Closed codes the CLI may report; a test keeps this equal to every code
# this module raises.
ERROR_CODES = frozenset(
    "image_retention_" + code
    for code in (
        "failed",
        "operation_incomplete",
        "partial_source",
        "product_state_invalid",
        "provider_managed",
        "reference_invalid",
        "retired_state_invalid",
        "switch_open",
        "unknown_state",
    )
)


class RetentionError(ValueError):
    """A retirement precondition failed; ``args[0]`` is a closed code."""


def _require(condition, code):
    if not condition:
        raise RetentionError(code)


def _name(revision, part):
    name = "source-" + revision
    return name if part == "source" else f"{name}.{part}.json"


def _sources(descriptor, code):
    """Group one directory's staged entries by revision.

    :return: ``{revision: {part, ...}}`` where a part is ``source`` or a
        receipt phase. Any other name, type or owner fails with ``code``.
    """
    groups = {}
    for name in os.listdir(descriptor):
        if staging.SLOT.fullmatch(name):
            part, kind = "source", stat.S_ISDIR
        elif staging.RECORD.fullmatch(name):
            part, kind = name[48:-5], stat.S_ISREG
        else:
            raise RetentionError(code)
        info = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
        _require(kind(info.st_mode) and info.st_uid == os.geteuid(), code)
        groups.setdefault(name[7:47], set()).add(part)
    return groups


def _open(stack, parent_fd, name, code):
    try:
        descriptor = private_io.open_child_directory(parent_fd, name)
    except (OSError, ValueError):
        raise RetentionError(code) from None
    stack.callback(os.close, descriptor)
    return descriptor


def _revision(descriptor, name):
    try:
        value = build._record(descriptor, name)
    except (OSError, ValueError, RecursionError):
        raise RetentionError("image_retention_reference_invalid") from None
    revision = value.get("revision") if type(value) is dict else None
    _require(
        type(revision) is str and REVISION.fullmatch(revision) is not None,
        "image_retention_reference_invalid",
    )
    return revision


def _directory(descriptor, label, records, found):
    """Add the builds that one slot or binding names.

    An empty directory names nothing; any other must hold the record its
    writer publishes first.
    """
    names = set(os.listdir(descriptor))
    _require(
        not names or records[0] in names, "image_retention_reference_invalid"
    )
    for record in records:
        if record in names:
            found.setdefault(_revision(descriptor, record), set()).add(label)


def _slots(stack, store, names, found):
    for parent, pattern, records in SLOT_PARENTS:
        if parent not in names:
            continue
        code = "image_retention_reference_invalid"
        parent_fd = _open(stack, store.fd, parent, code)
        for slot in sorted(os.listdir(parent_fd)):
            _require(pattern.fullmatch(slot) is not None, code)
            descriptor = _open(stack, parent_fd, slot, code)
            _directory(descriptor, parent + "/" + slot, records, found)


def references(store):
    """Return every staged revision that a product record names.

    :return: ``{revision: {label, ...}}``; a label names the record or
        directory, such as ``active.json`` or ``releases/<slot>``.
    """
    names = set(os.listdir(store.fd))
    found = {}
    for record in ROOT_RECORDS:
        if record in names:
            found.setdefault(_revision(store.fd, record), set()).add(record)
    with ExitStack() as stack:
        _slots(stack, store, names, found)
        for binding in (bindings.ROUTED, bindings.STANDBY):
            if binding in names:
                descriptor = _open(
                    stack,
                    store.fd,
                    binding,
                    "image_retention_reference_invalid",
                )
                _directory(descriptor, binding, BINDING_RECORDS, found)
    return found


def _retired(store):
    """Read ``retired-images/`` before anything moves.

    :return: the next entry name, and the entry that an interrupted
        retirement left unsealed as ``(name, {revision: parts})`` or None.
    """
    if RETIRED not in os.listdir(store.fd):
        return "0001", None
    code = "image_retention_retired_state_invalid"
    unsealed = []
    with ExitStack() as stack:
        parent = _open(stack, store.fd, RETIRED, code)
        names = sorted(os.listdir(parent))
        _require(all(ENTRY.fullmatch(name) for name in names), code)
        last = max(map(int, names), default=0)
        _require(last < MAX_RETIRED, code)
        for name in names:
            with ExitStack() as entry_stack:
                entry = _open(entry_stack, parent, name, code)
                if SEAL not in os.listdir(entry):
                    unsealed.append((name, _sources(entry, code)))
    _require(len(unsealed) <= 1, code)
    return f"{last + 1:04d}", (unsealed[0] if unsealed else None)


def _resume(moved, sources):
    """Plan the moves that finish an interrupted retirement.

    :param moved: the unsealed entry's sources; a whole one is finished.
    :param sources: ``image-builds/`` sources; a source the entry holds in
        part leaves this mapping.
    :return: ``{revision: parts still in image-builds}``.
    """
    pending = {}
    for revision, parts in moved.items():
        if parts in (COMPLETE, STAGED):
            continue
        left = sources.pop(revision, set())
        _require(
            parts.isdisjoint(left) and (parts | left) in (COMPLETE, STAGED),
            "image_retention_retired_state_invalid",
        )
        pending[revision] = left
    return pending


def _moves(descriptor, plan):
    return [
        (descriptor, _name(revision, part))
        for revision in sorted(plan)
        for part in ORDER
        if part in plan[revision]
    ]


def _record(plan, kept):
    return {
        "sources": {
            revision: "images_staged"
            if "image-complete" in parts
            else "source_staged"
            for revision, parts in sorted(plan.items())
        },
        "kept": kept,
    }


def _seal(store, name, moves, record):
    """Move into ``retired-images/<name>``, created if absent, and seal it."""
    with ExitStack() as stack:
        parent = private_io.open_child_directory(
            store.fd, RETIRED, create=RETIRED not in os.listdir(store.fd)
        )
        stack.callback(os.close, parent)
        entry = private_io.open_child_directory(
            parent, name, create=name not in os.listdir(parent)
        )
        stack.callback(os.close, entry)
        teardown.seal(entry, KIND, moves, record)
        os.fsync(parent)
    return RETIRED + "/" + name


def _admit(config, store):
    _require(
        isinstance(config, ProductConfig)
        and isinstance(store, StateStore)
        and store.root == config.state_root,
        "image_retention_product_state_invalid",
    )
    names = set(os.listdir(store.fd))
    _require(bindings.JOURNAL not in names, "image_retention_switch_open")
    try:
        managed = enrollment.owner(store.root) is not None
    except (OSError, ValueError):
        managed = True
    _require(not managed, "image_retention_provider_managed")
    _require(
        all(
            receipt["status"] != "started"
            for receipt in operation_receipts(store)
        ),
        "image_retention_operation_incomplete",
    )
    return names


def _retire_unnamed(config, store):
    names = _admit(config, store)
    retired = resumed = None
    retire, kept = {}, {}
    if PARENT not in names:
        return retired, resumed, retire, kept
    with ExitStack() as stack:
        parent = _open(
            stack, store.fd, PARENT, "image_retention_unknown_state"
        )
        sources = _sources(parent, "image_retention_unknown_state")
        following, interrupted = _retired(store)
        pending = _resume(interrupted[1], sources) if interrupted else {}
        _require(
            all(parts in (COMPLETE, STAGED) for parts in sources.values()),
            "image_retention_partial_source",
        )
        found = references(store)
        _require(
            found.keys().isdisjoint(pending),
            "image_retention_retired_state_invalid",
        )
        retire = {r: p for r, p in sources.items() if r not in found}
        kept = {r: sorted(found[r]) for r in sorted(sources) if r in found}
        # Every check above precedes the first move.
        if interrupted is not None:
            name, moved = interrupted
            whole = {r: p | pending.get(r, set()) for r, p in moved.items()}
            resumed = _seal(
                store, name, _moves(parent, pending), _record(whole, kept)
            )
        if retire:
            retired = _seal(
                store,
                following,
                _moves(parent, retire),
                _record(retire, kept),
            )
        private_io.verify_directory(parent, config.state_root / PARENT)
    return retired, resumed, retire, kept


def retire_images(config, store):
    """Move staged image sources that no record names to ``retired-images/``.

    An earlier retirement that was interrupted is finished first. Sources
    that a record names are kept; see the module docstring for the rule.

    :return: the new ``retired-images/`` entry or None, the finished
        interrupted entry or None, the retired revisions, and each kept
        revision with the records that name it.
    """
    try:
        retired, resumed, retire, kept = _retire_unnamed(config, store)
    except RetentionError:
        raise
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RecursionError,
        OverflowError,
    ):
        raise RetentionError("image_retention_failed") from None
    return {
        "schema_version": 1,
        "status": "images_retired",
        "active_changed": False,
        "retired": retired,
        "resumed": resumed,
        "sources": sorted(retire),
        "kept": kept,
        "staged": len(kept),
        "limit": staging.MAX_SOURCE_SLOTS,
    }
