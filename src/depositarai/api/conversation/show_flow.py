"""Print the conversation graph in Mermaid."""

from .agents.load import extensions_from_environment
from .flow import Step, load


def picture(steps: dict[str, Step]) -> str:
    first = next(iter(steps))
    lines = [
        "flowchart TD",
        f"    queue[Queue and deadline] -->|admitted| step_{first}",
        "    queue -->|full, first search| plain[Plain search]",
        "    queue -->|full, other request| busy[Busy]",
        "    plain --> end_reply[Reply]",
    ]
    for name, step in steps.items():
        node, piece = f"step_{name}", step.piece
        asks = f"<br>asks {', '.join(piece.models)}" if piece.models else ""
        lines.append(f"    {node}[{type(piece).__name__}{asks}]")
        for port, target in step.targets.items():
            dest = "end_reply" if target == "end" else f"step_{target}"
            kind = piece.Output[port].__name__
            lines.append(f"    {node} -->|{port} · {kind}| {dest}")
        if piece.can_fail_to_plan:
            lines.append(f"    {node} -->|no plan, first search| plain")
            lines.append(f"    {node} -->|no plan, existing search| end_reply")
    return "\n".join(lines)


if __name__ == "__main__":
    extensions_from_environment()
    print(picture(load()))
