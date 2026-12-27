"""Define, check and run the steps of a message or summary."""

import re
from abc import ABC, abstractmethod
from collections.abc import Mapping
from types import UnionType
from typing import TYPE_CHECKING, Any, ClassVar, Generic, NamedTuple, TypeVar

from pydantic import ValidationError

from depositarai.api.shared.model_slots import CHAT_ROLES
from depositarai.catalog.query import MAX_QUERY_CHARS
from depositarai.query_text import message_refusal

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
    """One step of flow.yaml: take Input, return an outcome and its value.

    In flow.yaml, give the step an id and its class (file.Class). For each
    key in Output, next names a row below with exactly this Input type, or
    end for a reply. An optional outcome may be absent. See connected.

    At startup the loader calls __init__ once per step without arguments.
    Read a file beside your code there, with Path(__file__).with_name(...).
    Requests at the same time share self, so keep nothing of a visitor in it.
    """

    Input: ClassVar[type | UnionType]
    Output: ClassVar[dict[str, type]]
    # Outcomes that a flow may leave out, and those that this flow connects.
    optional: ClassVar[tuple[str, ...]] = ()
    connected: frozenset[str] = frozenset()
    # Roles the piece may ask, for the picture. This does not select models.
    possible_models: tuple[str, ...] = ()

    @abstractmethod
    async def run(self, turn: _Turn, value: _Value) -> tuple[str, object]:
        """Return one of the outcomes and its value.

        This runs in the event loop. Put slow synchronous work in a thread.
        """


class MessagePiece(
    Piece[TurnContext[_Request], _Value], Generic[_Value, _Request]
):
    """Handle a message or a changed filter.

    The turn is a TurnContext. turn.locale is the language of the page, or
    None for older callers. turn.step_data keeps something for a later step,
    and turn.answer() makes a reply that needs no search. For a type checker,
    MessagePiece[Value, Request] names the types of value and turn.request.

    A step of a site usually stands in one of these places:

    - Before ReadMessage or LiteralTopic, to change the question. Take and
      return a TurnRequest (wire/types.py), and lead entry.message to the
      step. A question has at most 512 characters, so check the new one:

        try:
            changed = TurnRequest.model_validate(
                {**value.model_dump(), "query": text}
            )
        except ValueError:
            changed = value  # Too long: search for the words as typed.

      The AI summary needs a step of its own. See SummaryPiece.

    - Before Search, to look for more words, such as synonyms. Take and
      return a PlannedSearch (commit.py), and lead ApplyPlan and
      EditConditions to the step. Return replace(value, added_words=text).
    - After Search and PlainSearch, to say something about the results. Take
      and return a TurnResponse (wire/turn_replies.py), and set result_note
      for a line below the AI summary. The datasets are value.search.cards,
      but value.search is None if no search was possible.

    docs/guide/reading-the-code.md shows a whole step with its test.
    """


class SummaryPiece(Piece["Summary", _Value]):
    """Write the AI summary.

    The turn is a Summary. Its OverviewRequest names up to five datasets
    chosen by the website, at most two per publisher. Return SummaryReply
    with cited sentences. For a line about the whole list use MessagePiece.

    For a new search, OverviewRequest.query has the words as typed. To change
    them, take and return an OverviewRequest before CollectRecords.
    """


class PlacedPiece(NamedTuple, Generic[_Turn]):
    piece: Piece[_Turn]
    targets: dict[str, str]
    entries: tuple[str, ...] = ()


_ENTRIES = {"message": TurnRequest, "edit": ConditionEditRequest}
_ROLES = sorted(CHAT_ROLES | {"embedding", "reranker"})


def _piece(path: object, base: type[Piece[_Turn]]) -> Piece[_Turn]:
    parts = str(path).split(".")
    if (
        not isinstance(path, str)
        or len(parts) < 2
        or not all(part.isidentifier() for part in parts)
    ):
        raise SettingsError("class: name the file and the class: file.Class")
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
    finish: type = TurnResponse,
    start: type | None = None,
) -> dict[str, PlacedPiece[_Turn]]:
    if not isinstance(rows, list) or not rows:
        raise SettingsError("give a nonempty list of steps")
    # A list for messages begins with their two entries, one for the summary
    # with its first step.
    begin = 1 if start else 2
    steps: dict[str, PlacedPiece[_Turn]] = {}
    mistakes: list[str] = []
    links = {}
    if start is None:
        with collect_mistakes("row 1", mistakes):
            links = _entry_links(rows[0])
    for index, row in enumerate(rows[begin - 1 :], begin):
        with collect_mistakes(f"row {index}", mistakes):
            _row(row, steps, base)
    if mistakes:
        raise SettingsError(*mistakes)
    if start is None:
        _entries(steps, links)
    elif next(iter(steps.values())).piece.Input is not start:
        raise SettingsError(
            f"row 1: class: start with Input = {start.__name__}"
        )
    _check(steps, finish, begin)
    if start is None:
        _check_message(steps)
    return steps


def _entry_links(row: object):
    if isinstance(row, dict):
        for key in row:
            if key != "entry":
                name = (
                    key
                    if isinstance(key, str) and key.isidentifier()
                    else "key"
                )
                raise SettingsError(f"{name}: use only entry")
    links = row.get("entry") if isinstance(row, dict) else None
    if not isinstance(links, dict) or links.keys() != _ENTRIES.keys():
        raise SettingsError("begin with entry: {message: STEP, edit: STEP}")
    return links


def _entries(steps: dict[str, PlacedPiece], links: Mapping[str, Any]):
    for port, kind in _ENTRIES.items():
        name = links[port]
        if not isinstance(name, str) or name not in steps:
            raise SettingsError(
                f"row 1: entry.{port}: no row has this id. Copy the whole "
                "list from src/depositarai/flow.yaml, then change it"
            )
        if steps[name].piece.Input not in (kind, Request):
            raise SettingsError(
                f"row 1: entry.{port} must name a step taking {kind.__name__}"
            )
        step = steps[name]
        steps[name] = step._replace(entries=(*step.entries, port))


def _check_message(steps: dict[str, PlacedPiece]):
    # Steps import this module to declare their inputs and outputs.
    from .message import Judged
    from .planning import CountCatalog, NoPlan, PlanSearch

    for index, step in enumerate(steps.values(), 2):
        if isinstance(step.piece, PlanSearch) and "count" in step.targets:
            target = steps[step.targets["count"]]
            step.piece.retry_counts = any(
                port in target.targets and target.piece.Output[port] is NoPlan
                for port in ("no_count", "search_words")
            )
        if isinstance(step.piece, PlanSearch) and "planned" in step.targets:
            target = steps[step.targets["planned"]]
            if isinstance(target.piece, CountCatalog):
                raise SettingsError(
                    f"row {index}: next.planned: send ordinary plans to "
                    "ApplyPlan. Use next.count for CountCatalog."
                )

    judged = any(Judged in s.piece.Output.values() for s in steps.values())
    if judged and sum(s.piece.Input is NoPlan for s in steps.values()) != 1:
        raise SettingsError(
            "For a full queue, a flow returning Judged needs exactly "
            "one step with Input = NoPlan."
        )


def _check(steps: dict[str, PlacedPiece[_Turn]], finish: type, begin: int):
    reached = {k for k, s in steps.items() if s.entries} or {next(iter(steps))}
    later = dict(enumerate(steps, begin))
    for index, (name, (piece, targets, _)) in enumerate(steps.items(), begin):
        place = f"row {index}: "
        del later[index]
        if name not in reached:
            raise SettingsError(f"{place}id: {_unreached(name, steps, later)}")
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


def _unreached(
    name: str, steps: Mapping[str, PlacedPiece], later: Mapping[int, str]
):
    """Tell a row in the wrong place from one that no row names."""
    below = [
        f"{key} (row {row})"
        for row, key in later.items()
        if name in steps[key].targets.values()
    ]
    if below:
        return (
            f"put this row below {', '.join(below)}. "
            "A row can only lead to rows below it"
        )
    return "no row above leads to it. Write this id under next there"


def first_step(steps: Mapping[str, PlacedPiece], kind: type) -> str:
    """Name the entry for this type, or else the step that takes it."""
    for name, step in steps.items():
        if any(_ENTRIES[port] is kind for port in step.entries):
            return name
    return next(k for k, s in steps.items() if s.piece.Input is kind)


async def run(
    steps: dict[str, PlacedPiece[_Turn]],
    turn: _Turn,
    *,
    until: type | None = None,
    start: object | None = None,
) -> object:
    """Run the configured steps, optionally stopping at a typed boundary."""
    value = turn.request if start is None else start
    name = first_step(steps, type(value))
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
        value = _checked(turn, value)
        if expected is until:
            return value
        name = targets[port]
    return value


def _checked(turn: _Turn, value: object) -> object:
    """Blame the step that made a wrong request or reply, not a later one."""
    if not isinstance(value, TurnRequest | TurnResponse):
        return value
    # model_copy and in-place edits bypass validation. The dump leaves out
    # some fields that are empty, also when they have the wrong type.
    given = {name: getattr(value, name) for name in value.model_fields_set}
    given |= value.model_dump(warnings=False)
    try:
        checked = type(value).model_validate(given)
    except ValidationError as error:
        turn.failure = _failure(value, error)
        raise TypeError(turn.failure) from error
    # Keep the original reply for its private trace and the display operands
    # of its notices.
    return checked if isinstance(value, TurnRequest) else value


def _failure(value: TurnRequest | TurnResponse, error: ValidationError):
    """Name the fields. What they contain can be words of the visitor."""
    if isinstance(value, TurnResponse) and (
        value.status == "degraded" and value.notices
    ):
        return "PlainSearch: use result_note instead of notices"
    wrong = {each["loc"][0] for each in error.errors() if each["loc"]}
    kind = type(value)
    names = [f"{kind.__name__}.{n}" for n in kind.model_fields if n in wrong]
    failure = f"invalid {', '.join(names) or kind.__name__}"
    if isinstance(value, TurnRequest) and names == ["TurnRequest.query"]:
        wrong_length = (
            message_refusal({"query": value.query}) == "query length"
        )
        failure += (
            f": use 1 to {MAX_QUERY_CHARS} characters"
            if wrong_length
            else ": use words or numbers, without control characters"
        )
    return failure
