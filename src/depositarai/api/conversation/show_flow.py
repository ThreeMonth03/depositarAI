"""Print the conversation graph in Mermaid."""

from .agents.load import extensions_from_environment
from .engine import PlainSearch
from .flow import Piece, PlacedPiece
from .message import JudgeMessage


def picture(
    steps: dict[str, PlacedPiece], summary: dict[str, PlacedPiece]
) -> str:
    first = next(iter(steps))
    lines = [
        "flowchart TD",
        f"    queue[Queue and deadline] -->|admitted| step_{first}",
        "    queue -->|full, first search, skip steps| "
        f"bypass[{_label(PlainSearch())}]",
        "    queue -->|full, other request, skip steps| busy[Busy]",
        "    bypass --> end_reply[Reply]",
    ]
    lines.extend(_edges(steps, "step", "end_reply"))
    first = next(iter(summary))
    lines.extend(
        [
            "    overview[Overview slot and deadline]"
            f" -->|admitted| summary_{first}",
            "    overview -->|busy| busy",
            "    summary_reply[Overview reply]",
        ]
    )
    lines.extend(_edges(summary, "summary", "summary_reply"))
    return "\n".join(lines)


def _label(piece: Piece):
    name = type(piece).__name__
    if not piece.possible_models:
        return name
    roles = ", ".join(piece.possible_models)
    if isinstance(piece, JudgeMessage) and len(piece.possible_models) == 2:
        roles += " in parallel"
    return f"{name}<br>may ask {roles}"


def _edges(steps: dict[str, PlacedPiece], prefix: str, end: str):
    for name, step in steps.items():
        node, piece = f"{prefix}_{name}", step.piece
        yield f"    {node}[{_label(piece)}]"
        for port, target in step.targets.items():
            dest = end if target == "end" else f"{prefix}_{target}"
            kind = piece.Output[port].__name__
            yield f"    {node} -->|{port} · {kind}| {dest}"


if __name__ == "__main__":
    site = extensions_from_environment()
    print(picture(site.steps, site.summary))
