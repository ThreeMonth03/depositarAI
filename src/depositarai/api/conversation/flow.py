"""Define, check and run the steps of a message or summary."""

import re
from abc import ABC, abstractmethod
from types import UnionType
from typing import TYPE_CHECKING, Any, ClassVar, Generic, NamedTuple, TypeVar

from depositarai.api.shared.model_slots import CHAT_ROLES

from .agents.classes import check_call, collect_mistakes, create
from .context import Request, TurnContext
from .wire.agent_settings import SettingsError
from .wire.condition_edits import ConditionEditRequest
from .wire.turn_replies import TurnResponse
from .wire.types import TurnRequest

if TYPE_CHECKING:
    from .overview.ask import Summary

_Turn = TypeVar("_Turn", bound="TurnContext | Summary", default=Any)
_Value = TypeVar("_Value", default=Any)
_Request = TypeVar("_Request", bound=Request, default=Request)


class Piece(ABC, Generic[_Turn, _Value]):
    """Take Input and return an outcome and its Output value.

    At startup the loader calls __init__ once per step without arguments.
    Read settings beside __file__ there. Concurrent requests share self.
    Keep request data on turn. Test without models by passing your site
    folder to tests.support.site_flow.site_engine.
    """

    Input: ClassVar[type | UnionType]
    Output: ClassVar[dict[str, type]]  # First outcome for the main path.
    optional: ClassVar[tuple[str, ...]] = ()
    connected: frozenset[str] = frozenset()
    # Roles the piece may ask, for the picture. This does not select models.
    possible_models: tuple[str, ...] = ()
    parallel = False

    @abstractmethod
    async def run(self, turn: _Turn, value: _Value) -> tuple[str, object]:
        """Use the turn's services and return an outcome and its value.

        This runs in the event loop. Put slow synchronous work in a thread.
        """


class MessagePiece(
    Piece[TurnContext[_Request], _Value], Generic[_Value, _Request]
):
    """Handle a message or edit using TurnContext.

    Use turn.locale for the page language, or None for older callers.
    See turn.answer for a standalone reply and TurnResponse for searches.
    """


class SummaryPiece(Piece["Summary", _Value]):
    """Handle a summary using Summary. Return SummaryReply at the end."""


class PlacedPiece(NamedTuple, Generic[_Turn]):
    piece: Piece[_Turn]
    targets: dict[str, str]
    entry: str = ""


_DISPATCH = "depositarai.api.conversation.message.Dispatch"
_ENTRIES = {"message": TurnRequest, "edit": ConditionEditRequest}
_ROLES = sorted(CHAT_ROLES | {"embedding", "reranker"})


def _piece(path: object, base: type[Piece[_Turn]]) -> Piece[_Turn]:
    if not isinstance(path, str) or not all(
        part.isidentifier() for part in path.split(".")
    ):
        raise SettingsError("class: use module.Class for a Piece")
    try:
        piece = create(path, Piece)
        if isinstance(piece, (MessagePiece, SummaryPiece)) and not isinstance(
            piece, base
        ):
            raise SettingsError(f"use {base.__name__} for this list")
        check_call(path, piece.run, "run", "turn", "value", asynchronous=True)
        _check_piece(piece)
    except SettingsError as error:
        raise SettingsError(f"class: {error}") from None
    # The module of a site can fail in any way while Python imports it.
    except Exception as error:  # noqa: BLE001
        raise SettingsError(
            f"class: cannot import a Piece ({type(error).__name__}). "
            "Use module.Class"
        ) from None
    return piece


def _check_piece(piece: Piece):
    _check_types(piece)
    if hasattr(piece, "models") or hasattr(piece, "possible_model"):
        raise SettingsError("use possible_models")
    models = piece.possible_models
    if not isinstance(models, tuple) or any(
        not isinstance(m, str) or m not in _ROLES for m in models
    ):
        raise SettingsError(
            f"possible_models: use a tuple of roles from {_ROLES}"
        )


def _check_types(piece: Piece):
    declared = getattr(piece, "Input", None)
    if not isinstance(declared, type) and declared != Request:
        raise SettingsError("declare an Input type")
    outputs = getattr(piece, "Output", None)
    if not isinstance(outputs, dict) or not outputs:
        raise SettingsError("declare Output as a nonempty mapping")
    optional = piece.optional
    if not isinstance(optional, tuple) or set(optional) - outputs.keys():
        raise SettingsError("optional must be a tuple of Output keys")
    for name, kind in outputs.items():
        if not isinstance(name, str) or not name:
            raise SettingsError("Output keys must be nonempty names")
        if not isinstance(kind, type):
            raise SettingsError("Output values must be types")


def _row(
    row: object, steps: dict[str, PlacedPiece[_Turn]], base: type[Piece[_Turn]]
) -> None:
    if not isinstance(row, dict):
        raise SettingsError("each step needs id, class and next")
    name = row.get("id")
    if not isinstance(name, str) or not re.fullmatch("[a-z][a-z0-9_]*", name):
        raise SettingsError(
            "id: start with a lowercase letter, "
            "then use lowercase letters, digits or _"
        )
    if name in steps or name == "end":
        raise SettingsError("id: choose a unique name other than end")
    if row.keys() - {"id", "class", "next"}:
        raise SettingsError("use only id, class and next")
    piece = _piece(row.get("class"), base)
    targets = row.get("next")
    ports = piece.Output.keys()
    needed = ports - set(piece.optional)
    if not isinstance(targets, dict) or not needed <= targets.keys() <= ports:
        optional = (
            f", optional {list(piece.optional)}" if piece.optional else ""
        )
        raise SettingsError(f"next: use exactly {sorted(needed)}{optional}")
    steps[name] = PlacedPiece(piece, targets.copy())


def prepare(
    rows: Any,
    base: type[Piece[_Turn]],
    start: type | UnionType = Request,
    finish: type = TurnResponse,
) -> dict[str, PlacedPiece[_Turn]]:
    if not isinstance(rows, list) or not rows:
        raise SettingsError("give a nonempty list of steps")
    first = rows[0] if isinstance(rows[0], dict) else {}
    legacy = first.get("class") == _DISPATCH
    header = legacy or "entry" in first
    steps: dict[str, PlacedPiece[_Turn]] = {}
    mistakes: list[str] = []
    for index, row in enumerate(rows[header:], 1 + header):
        with collect_mistakes(f"row {index}", mistakes):
            _row(row, steps, base)
    if mistakes:
        raise SettingsError(*mistakes)
    if header:
        if base is not MessagePiece:
            raise SettingsError("row 1: use entry only for message or literal")
        _entries(steps, first, legacy)
    elif next(iter(steps.values())).piece.Input != start:
        expected = start.__name__ if isinstance(start, type) else "Request"
        raise SettingsError(f"row 1: class: start with Input = {expected}")
    _check(steps, finish, 1 + header)
    if base is MessagePiece:
        _check_fallback(steps)
    return steps


def _entries(steps: dict[str, PlacedPiece], first: dict, legacy: bool):
    keys = {"id", "class", "next"} if legacy else {"entry"}
    if first.keys() != keys or (legacy and not isinstance(first["id"], str)):
        raise SettingsError("row 1: put only entry here.")
    links = first.get("next" if legacy else "entry")
    if not isinstance(links, dict) or links.keys() != _ENTRIES.keys():
        raise SettingsError("row 1: entry needs message and edit.")
    for port, kind in _ENTRIES.items():
        name = links[port]
        if (
            not isinstance(name, str)
            or name not in steps
            or steps[name].piece.Input is not kind
        ):
            raise SettingsError(
                f"row 1: entry.{port} must name a step taking {kind.__name__}"
            )
        steps[name] = steps[name]._replace(entry=port)
    if legacy:
        _old_counts(steps)


def _old_counts(steps: dict[str, PlacedPiece]):
    from .planning import CountCatalog, PlanSearch

    counters = {
        k: s.targets["search"]
        for k, s in steps.items()
        if isinstance(s.piece, CountCatalog)
    }
    for piece, targets, _ in steps.values():
        if isinstance(piece, PlanSearch) and "count" not in targets:
            name = targets.get("planned")
            if isinstance(name, str) and name in counters:
                targets.update(count=name, planned=counters[name])


def _check_fallback(steps: dict[str, PlacedPiece]):
    # Steps import this module to declare their inputs and outputs.
    from .message import Judged
    from .planning import NoPlan

    judged = any(Judged in s.piece.Output.values() for s in steps.values())
    if judged and sum(s.piece.Input is NoPlan for s in steps.values()) != 1:
        raise SettingsError(
            "For a full queue, a flow returning Judged needs exactly "
            "one step with Input = NoPlan."
        )


def _check(steps: dict[str, PlacedPiece[_Turn]], finish: type, begin: int):
    reached = {k for k, s in steps.items() if s.entry} or {next(iter(steps))}
    later = dict(enumerate(steps, begin))
    for index, (name, (piece, targets, _)) in enumerate(steps.items(), begin):
        place = f"row {index}: "
        del later[index]
        if name not in reached:
            raise SettingsError(f"{place}id: connect an earlier outcome to it")
        piece.connected = frozenset(targets)
        for port, target in targets.items():
            given = piece.Output[port]
            allowed = {
                key: f"{key} (row {row})"
                for row, key in later.items()
                if steps[key].piece.Input is given
            }
            if given is finish:
                allowed["end"] = "end"
            if target not in allowed:
                raise SettingsError(
                    f"{place}next.{port}: send {given.__name__} to a later "
                    f"step or end for {finish.__name__}. "
                    f"Allowed: {list(allowed.values())}"
                )
            reached.add(target)


def entry_for(steps: dict[str, PlacedPiece], kind: type, *, fallback=False):
    for name, step in steps.items():
        if step.piece.Input is kind and (step.entry or fallback):
            return name
    if fallback:
        raise ValueError("expected one entry for the fallback")
    return next(iter(steps))


async def run(
    steps: dict[str, PlacedPiece[_Turn]],
    turn: _Turn,
    *,
    until: type | None = None,
    start: object | None = None,
) -> object:
    """Run the configured steps, optionally stopping at a typed boundary."""
    value = turn.request if start is None else start
    name = entry_for(steps, type(value), fallback=start is not None)
    while name != "end":
        turn.step = name
        piece, targets, _ = steps[name]
        result = await piece.run(turn, value)
        if not isinstance(result, tuple) or len(result) != 2:
            turn.failure = "return (outcome, value)"
            raise TypeError(turn.failure)
        port, value = result
        if not isinstance(port, str) or port not in targets:
            turn.failure = f"expected one of {list(targets)}"
            raise TypeError(turn.failure)
        expected = piece.Output[port]
        if type(value) is not expected:
            turn.failure = f"{port} requires {expected.__name__}"
            raise TypeError(turn.failure)
        if expected is until:
            return value
        name = targets[port]
    return value
