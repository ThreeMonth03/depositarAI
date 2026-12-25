"""Define, check and run the steps of a message or summary."""

import inspect
import re
from abc import ABC, abstractmethod
from collections.abc import Callable
from types import UnionType
from typing import Any, ClassVar, NamedTuple

from .agents.classes import collect_mistakes, create
from .context import Request, TurnContext
from .wire.agent_settings import SettingsError
from .wire.turn_replies import TurnResponse


class Piece(ABC):
    """Take one Input and return an outcome and its declared value.

    Each outcome goes to a later step with exactly that Input, or to end
    with the reply type of the flow. Instances serve concurrent requests.
    Keep request data in the context and values, not on self.
    """

    Input: ClassVar[type | UnionType]
    Output: ClassVar[dict[str, type]]
    # Roles the piece may ask, for the picture. This does not select models.
    possible_models: tuple[str, ...] = ()

    @abstractmethod
    async def run(self, turn: Any, value: Any) -> tuple[str, object]:
        """Use the turn's services and return an outcome and its value."""


class PlacedPiece(NamedTuple):
    piece: Piece
    targets: dict[str, str]


def _piece(path: object) -> Piece:
    if not isinstance(path, str) or not path:
        raise SettingsError(f"class {path!r}: use module.Class for a Piece")
    try:
        piece = create(path, Piece)
    except SettingsError:
        raise
    except ModuleNotFoundError as error:
        raise SettingsError(
            f"cannot import {path}: no module {error.name}. "
            "Use module.Class for a Piece"
        ) from None
    except Exception as error:  # noqa: BLE001
        raise SettingsError(
            f"cannot import {path} ({type(error).__name__}). "
            "Use module.Class for a Piece"
        ) from None

    _check_piece(path, piece)
    return piece


def _check_piece(path: str, piece: Piece):
    if not callable(getattr(piece, "run", None)):
        raise SettingsError(
            f"{path}: missing run. Define async run(turn, value)"
        )
    if not inspect.iscoroutinefunction(piece.run):
        raise SettingsError(f"{path}: use async def run(self, turn, value)")
    try:
        inspect.signature(piece.run).bind(None, None)
    except (TypeError, ValueError):
        raise SettingsError(f"{path}: run must take (turn, value)") from None
    _check_types(path, piece)
    if hasattr(piece, "models"):
        raise SettingsError(f"{path}: use possible_models instead of models")
    models = piece.possible_models
    if not isinstance(models, tuple) or any(
        not isinstance(model, str) or not model for model in models
    ):
        raise SettingsError(
            f"{path}: possible_models must be a tuple of names"
        )


def _check_types(path: str, piece: Piece):
    declared = getattr(piece, "Input", None)
    if not isinstance(declared, type) and declared != Request:
        raise SettingsError(f"{path}: declare an Input type")
    outputs = getattr(piece, "Output", None)
    if not isinstance(outputs, dict) or not outputs:
        raise SettingsError(f"{path}: declare Output as a nonempty mapping")
    for name, kind in outputs.items():
        if not isinstance(name, str) or not name:
            raise SettingsError(f"{path}: Output keys must be nonempty names")
        if not isinstance(kind, type):
            raise SettingsError(f"{path}: Output.{name} must be a type")


def _row(row: object, steps: dict[str, PlacedPiece]) -> None:
    if not isinstance(row, dict):
        raise SettingsError("each step needs id, class and next")
    name = row.get("id")
    if not isinstance(name, str) or not re.fullmatch("[a-z][a-z0-9_]*", name):
        raise SettingsError(
            f"id {name!r}: start with a lowercase letter, "
            "then use lowercase letters, digits or _"
        )
    if name in steps or name == "end":
        raise SettingsError(f"{name}: choose a unique id other than end")
    if extra := row.keys() - {"id", "class", "next"}:
        raise SettingsError(f"remove {list(extra)}. Use id, class and next")
    piece = _piece(row.get("class"))
    targets = row.get("next")
    if not isinstance(targets, dict) or targets.keys() != piece.Output.keys():
        raise SettingsError(
            f"next {targets!r}: use exactly {list(piece.Output)}"
        )
    steps[name] = PlacedPiece(piece, targets)


def prepare(
    rows: Any, start: type | UnionType = Request, finish: type = TurnResponse
) -> dict[str, PlacedPiece]:
    if not isinstance(rows, list) or not rows:
        raise SettingsError("give a nonempty list of steps")
    steps: dict[str, PlacedPiece] = {}
    mistakes: list[str] = []
    for index, row in enumerate(rows, 1):
        name = row.get("id") if isinstance(row, dict) else None
        place = f"row {index}" + (f": {name}" if isinstance(name, str) else "")
        with collect_mistakes(place, mistakes):
            _row(row, steps)
    if mistakes:
        raise SettingsError(*mistakes)
    first = next(iter(steps))
    if steps[first].piece.Input != start:
        expected = start.__name__ if isinstance(start, type) else "Request"
        raise SettingsError(f"row 1: {first}: start with Input = {expected}")
    _check(steps, first, finish)
    return steps


def _check(steps: dict[str, PlacedPiece], first: str, finish: type):
    reached, later = {first}, list(steps)
    for index, (name, (piece, targets)) in enumerate(steps.items(), 1):
        place = f"row {index}: {name}"
        later.remove(name)
        if name not in reached:
            raise SettingsError(f"{place}: connect an earlier outcome to it")
        for port, target in targets.items():
            given = piece.Output[port]
            allowed = [key for key in later if steps[key].piece.Input is given]
            if given is finish:
                allowed.append("end")
            if target not in allowed:
                raise SettingsError(
                    f"{place}.next.{port}: {target!r} cannot receive "
                    f"{given.__name__}. Choose a later step or end "
                    f"for {finish.__name__}. Allowed: {allowed}"
                )
            reached.add(target)


async def run(
    steps: dict[str, PlacedPiece],
    turn: Any,
    observe: Callable[[TurnContext, object], None] | None = None,
) -> object:
    name = next(iter(steps))
    value: object = turn.request
    while name != "end":
        turn.step = name
        piece, targets = steps[name]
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
        if observe is not None:
            observe(turn, value)
        name = targets[port]
    return value
