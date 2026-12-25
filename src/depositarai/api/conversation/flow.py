"""Load and run the conversation graph."""

import os
import re
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, ClassVar, NamedTuple

import yaml
from django.utils.module_loading import import_string

from .agents.load import VARIABLE
from .context import TurnContext
from .wire.turn_replies import TurnResponse

DEFAULT = Path(__file__).parents[2] / "flow.yaml"


class Piece(ABC):
    """Take one Input and return an outcome and its declared value.

    Instances serve concurrent turns. Only a TurnResponse can go to end.
    """

    Input: ClassVar[type]
    Output: ClassVar[dict[str, type]]
    # The models that it asks, by their names in the settings of the site.
    models: ClassVar[tuple[str, ...]] = ()
    # Whether the engine searches plainly if this piece gets no plan.
    can_fail_to_plan = False

    @abstractmethod
    async def run(
        self, turn: TurnContext[Any], value: Any
    ) -> tuple[str, object]:
        """Use the turn's services and return a port and a value."""


class Step(NamedTuple):
    piece: Piece
    targets: dict[str, str]


def _piece(name: str, row: dict[str, Any]) -> Piece:
    try:
        cls = import_string(row["class"])
        if not issubclass(cls, Piece):
            raise TypeError
        piece = cls()
    except (KeyError, ValueError, ImportError, TypeError, AttributeError):
        raise ValueError(f"{name}: choose a Piece class.") from None
    if not isinstance(getattr(piece, "Input", None), type):
        raise ValueError(f"{name}: declare an Input type.")
    outputs = getattr(piece, "Output", None)
    if not isinstance(outputs, dict) or not outputs:
        raise ValueError(f"{name}: declare named outputs.")
    if any(not isinstance(t, type) for t in outputs.values()):
        raise ValueError(f"{name}: give each outcome a type.")
    return piece


def prepare(rows: Any) -> dict[str, Step]:
    if not isinstance(rows, list) or not rows:
        raise ValueError("Add a first step to flow.yaml.")
    steps: dict[str, Step] = {}
    for row in rows:
        name = row.get("id") if isinstance(row, dict) else None
        if not isinstance(name, str) or not re.fullmatch(
            "[a-z][a-z0-9_]*", name
        ):
            raise ValueError("Give each step a lowercase id.")
        if name in steps or name == "end":
            raise ValueError(f"{name}: choose a unique id other than end.")
        if extra := row.keys() - {"id", "class", "next"}:
            raise ValueError(f"{name}: remove {sorted(extra)}.")
        piece = _piece(name, row)
        targets = row.get("next")
        if (
            not isinstance(targets, dict)
            or targets.keys() != piece.Output.keys()
        ):
            raise ValueError(
                f"{name}: give next exactly {list(piece.Output)}."
            )
        steps[name] = Step(piece, targets)
    first = next(iter(steps))
    if steps[first].piece.Input is not TurnContext:
        raise ValueError(f"{first}: start with TurnContext.")
    _check(steps, first)
    return steps


def _check(steps: dict[str, Step], first: str):
    reached, later = {first}, set(steps)
    for name, (piece, targets) in steps.items():
        later.remove(name)
        if name not in reached:
            raise ValueError(f"{name}: connect an earlier outcome to it.")
        for port, target in targets.items():
            if not isinstance(target, str) or target not in later | {"end"}:
                raise ValueError(f"{name}.{port}: choose a later step or end.")
            given = piece.Output[port]
            needed = (
                TurnResponse if target == "end" else steps[target].piece.Input
            )
            if given is not needed:
                raise ValueError(
                    f"{name}.{port}: send {given.__name__} to a piece that "
                    f"accepts it instead of {needed.__name__}."
                )
            reached.add(target)


def load(folder: Path | None = None) -> dict[str, Step]:
    if folder is None and (file := os.environ.get(VARIABLE)):
        folder = Path(file).parent
    path = folder / "flow.yaml" if folder else DEFAULT
    try:
        rows = yaml.safe_load(
            (path if path.exists() else DEFAULT).read_bytes()
        )
    except (OSError, yaml.YAMLError):
        raise ValueError("Provide readable YAML in flow.yaml.") from None
    return prepare(rows)


async def run(steps: dict[str, Step], turn: TurnContext) -> TurnResponse:
    name = next(iter(steps))
    value: object = turn
    while name != "end":
        piece, targets = steps[name]
        port, value = await piece.run(turn, value)
        if port not in targets or type(value) is not piece.Output[port]:
            raise TypeError(
                f"{name}: return a declared outcome and its value."
            )
        name = targets[port]
    assert isinstance(value, TurnResponse)
    return value
