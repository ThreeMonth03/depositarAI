"""Print the conversation graph in Mermaid."""

from depositarai.api.shared.config import literal_search_enabled

from .agents.load import extensions_from_environment
from .flow import Piece, PlacedPiece
from .message import Judged, JudgeMessage
from .planning import NoPlan


def picture(
    steps: dict[str, PlacedPiece], summary: dict[str, PlacedPiece]
) -> str:
    first = next(iter(steps))
    lines = [
        "flowchart TD",
        f"    queue[Queue and deadline] -->|admitted| step_{first}",
        "    queue -->|otherwise full| busy[Busy]",
        "    end_reply[Reply]",
    ]
    if summary:
        lines.insert(
            2, f"    queue -->|full, first search with room| step_{first}"
        )
    lines.extend(_edges(steps, "step", "end_reply"))
    plain = [k for k, s in steps.items() if s.piece.Input is NoPlan]
    for key, step in steps.items():
        if (
            step.piece.Input is Judged
            or Judged not in step.piece.Output.values()
        ):
            continue
        node = f"step_{key}"
        lines.append(f"    {node} -->|full, no check| busy")
        if len(plain) == 1:
            lines.append(f"    {node} -->|full, allowed| step_{plain[0]}")
    if not summary:
        return "\n".join(lines)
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
    site = extensions_from_environment(literal=literal_search_enabled())
    print(picture(site.steps, site.summary))
    for line in site.missing_rows():
        print(f"%% {line}")
