"""Print the conversation graph in Mermaid."""

from depositarai.api.shared.config import literal_search_enabled

from .agents.load import extensions_from_environment
from .flow import Piece, PlacedPiece, entry_for
from .message import Judged
from .planning import NoPlan
from .wire.types import TurnRequest


def picture(
    steps: dict[str, PlacedPiece], summary: dict[str, PlacedPiece]
) -> str:
    plain = next((k for k, s in steps.items() if s.piece.Input is NoPlan), "")
    lines = ["flowchart TD", *_edges("step", steps, "queue", plain)]
    if summary:
        lines.extend(_edges("summary", summary, "overview"))
    return "\n".join(lines)


def _edges(
    prefix: str, steps: dict[str, PlacedPiece], queue: str, plain: str = ""
):
    yield f"    {queue}[{queue.title()} and deadline] -.-> {queue}_busy[Busy]"
    start = main = entry_for(steps, TurnRequest)
    for name, (piece, targets, entry) in steps.items():
        node = f"{prefix}_{name}"
        yield f"    {node}[{_label(piece)}]"
        if entry or name == start:
            label = entry or "admitted"
            if plain and name == start:
                label += " or full, first search with room"
            yield f"    {queue} -->|{label}| {node}"
        primary = ""
        if name == main:
            primary = next(iter(piece.Output))
            main = targets.get(primary, "end")
        yield from _links(node, prefix, targets, primary)
        if (
            plain
            and Judged in piece.Output.values()
            and piece.Input is not Judged
        ):
            yield f"    {node} -.->|full, no check| {node}_busy[Busy]"
            yield f"    {node} -.->|full, allowed| step_{plain}"


def _links(node: str, prefix: str, targets: dict[str, str], primary: str):
    for port, target in targets.items():
        dest = f"{prefix}_{target}"
        if target == "end":
            dest = f"{node}_{port}[Reply]"
        arrow = "==>" if port == primary else "-.->"
        label = f"|{port}|" if len(targets) > 1 else ""
        yield f"    {node} {arrow}{label} {dest}"


def _label(piece: Piece):
    name = type(piece).__name__
    if not piece.possible_models:
        return name
    roles = ", ".join(piece.possible_models)
    if piece.parallel:
        roles += " in parallel"
    return f"{name}<br>may ask {roles}"


if __name__ == "__main__":
    site = extensions_from_environment(literal=literal_search_enabled())
    print(picture(site.steps, site.summary))
    for line in site.missing_rows():
        print(f"%% {line}")
