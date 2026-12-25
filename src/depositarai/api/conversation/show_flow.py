"""Print the conversation graph in Mermaid."""

from .agents.load import extensions_from_environment
from .flow import PlacedPiece


def picture(steps: dict[str, PlacedPiece]) -> str:
    first = next(iter(steps))
    lines = [
        "flowchart TD",
        f"    queue[Queue and deadline] -->|admitted| step_{first}",
        "    queue -->|full, first search, skip steps| bypass[PlainSearch]",
        "    queue -->|full, other request, skip steps| busy[Busy]",
        "    bypass --> end_reply[Reply]",
    ]
    for name, step in steps.items():
        node, piece = f"step_{name}", step.piece
        asks = (
            f"<br>asks {', '.join(piece.possible_models)}"
            if piece.possible_models
            else ""
        )
        lines.append(f"    {node}[{type(piece).__name__}{asks}]")
        for port, target in step.targets.items():
            dest = "end_reply" if target == "end" else f"step_{target}"
            kind = piece.Output[port].__name__
            lines.append(f"    {node} -->|{port} · {kind}| {dest}")
    return "\n".join(lines)


if __name__ == "__main__":
    print(picture(extensions_from_environment().steps))
