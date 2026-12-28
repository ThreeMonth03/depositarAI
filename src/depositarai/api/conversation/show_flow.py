"""Draw the steps of a message and of the AI summary as a Mermaid picture.

    python -m depositarai.api.conversation.show_flow [WORDS.yaml]

Each box says what its step does, in the first sentence of its class. A step
stands in the frame of its file, and a click opens the file. WORDS.yaml gives
the words of the picture in another language. --folder FOLDER draws the
flow.yaml of a site, with the classes beside it.
"""

import argparse
import inspect
from collections.abc import Callable, Mapping
from itertools import groupby
from pathlib import Path

from depositarai.api.shared.config import literal_search_enabled

from .agents.classes import operator_diagnostics
from .agents.load import load
from .agents.yaml_settings import read_yaml
from .flow import MessagePiece, Piece, PlacedPiece, SummaryPiece, first_step
from .message import Judged, has_separate_subject
from .planning import NoPlan
from .wire.agent_settings import ExtensionSettings
from .wire.types import TurnRequest

_SOURCE = "https://github.com/ThreeMonth03/depositarAI/blob/main/src/"
_ENTRIES = {
    "message": "A visitor sends a message",
    "edit": "A visitor changes a filter",
}
_LABELS = {
    "agents": "site has agents",
    "scope": "subject model (scope)",
}
# GitHub needs room for the two lines of a title, and one look at night too.
_HEAD = """---
config:
  theme: base
  themeVariables:
    edgeLabelBackground: "#ffffff"
  flowchart:
    subGraphTitleMargin:
      top: 0
      bottom: 36
---
flowchart TB"""
# One color for the boxes of a file and a light one for its frame.
_COLORS = (
    ("#0066cc", "#eaf3fd"),
    ("#8944ab", "#f6edfb"),
    ("#b25000", "#fdf1e6"),
    ("#1a7f37", "#e9f6ec"),
    ("#0a7a83", "#e5f5f6"),
    ("#a2004f", "#fdeaf2"),
)

Steps = Mapping[str, PlacedPiece]


def picture(
    steps: Steps, summary: Steps, words: Mapping[str, str] | None = None
) -> str:
    say = (words or {}).get
    draw = _Picture(
        lambda text: say(text, _LABELS.get(text, text)).replace('"', "'")
    )
    draw.door("reply", "Results or an answer")
    for name, step in steps.items():
        for entry in step.entries:
            draw.door(entry, _ENTRIES[entry])
            draw.arrow(entry, f"step_{name}", thick=entry == "message")
    main = first_step(steps, TurnRequest)
    draw.steps("step", MessagePiece, steps, main, "reply")
    if has_separate_subject():
        draw.crowded(steps, main)
    if summary:
        first = next(iter(summary))
        draw.door("overview", "AI summary")
        draw.arrow("reply", f"summary_{first}", thick=True)
        draw.steps("summary", SummaryPiece, summary, first, "overview")
    return "\n".join(draw.lines + draw.styles)


class _Picture:
    def __init__(self, say: Callable[[str], str]):
        self.say = say
        self.lines = [_HEAD]
        self.styles = [
            "    classDef default fill:#fff,color:#1d1d1f,stroke-width:1.5px",
            "    classDef door fill:#1d1d1f,color:#fff,stroke:#1d1d1f",
            "    linkStyle default stroke:#6e6e73,color:#1d1d1f",
        ]
        self.frames = 0

    def door(self, node: str, text: str):
        self.lines.append(f'    {node}(["{self.say(text)}"]):::door')

    def arrow(
        self, start: str, end: str, label: str = "", *, thick: bool = False
    ):
        label = f"|{label}|" if label else ""
        arrow = "==>" if thick else "-->"
        self.lines.append(f"    {start} {arrow}{label} {end}")

    def crowded(self, steps: Steps, main: str):
        """The engine stops at the first Judged and restarts with NoPlan."""
        before = {main}
        for name, step in steps.items():
            if name not in before:
                continue
            if any(step.piece.Output[p] is Judged for p in step.targets):
                plain = first_step(steps, NoPlan)
                label = self.say("queue full")
                self.lines.append(
                    f"    step_{name} -.->|{label}| step_{plain}"
                )
            for port, target in step.targets.items():
                if step.piece.Output[port] is not Judged:
                    before.add(target)

    def steps(
        self, prefix: str, base: type[Piece], steps: Steps, main: str, end: str
    ):
        """Draw one list of steps, with a thick line along the usual way."""
        title = f"<b>{self.say(_sentence(base))}</b> · {base.__name__}"
        self.lines.append(f'    subgraph {prefix}s["{title}"]')
        usual = _usual_path(steps, main)
        for file, names in _by_file(steps):
            self.frame(
                file, prefix, {name: steps[name] for name in names}, usual
            )
        self.lines.append("    end")
        self.styles.append(
            f"    style {prefix}s fill:#fbfbfd,stroke:#d2d2d7,color:#1d1d1f"
        )
        for name, step in steps.items():
            node = f"{prefix}_{name}"
            first = usual.get(name)
            arrows = _arrows(step, first)
            for port, target in arrows:
                named = len(arrows) > 1 and (port != first or target == "end")
                self.arrow(
                    node,
                    end if target == "end" else f"{prefix}_{target}",
                    self.outcome(port) if named else "",
                    thick=port == first,
                )

    def frame(
        self, file: Path, prefix: str, steps: Steps, usual: Mapping[str, str]
    ):
        number, self.frames = self.frames, self.frames + 1
        dark, light = _COLORS[number % len(_COLORS)]
        package = Path(__file__).parent
        ours = file.is_relative_to(package.parents[1])
        shown = file.relative_to(package) if ours else file.name
        what = _sentence(inspect.getmodule(next(iter(steps.values())).piece))
        title = f"<b>{self.say(what)}</b><br>{shown}" if what else str(shown)
        self.lines.append(f'        subgraph file{number}["{title}"]')
        for name, step in steps.items():
            node = f"{prefix}_{name}"
            box = self.box(step, usual.get(name))
            self.lines.append(f'            {node}["{box}"]:::color{number}')
            if ours:
                link = _SOURCE + str(file.relative_to(package.parents[2]))
                self.styles.append(f'    click {node} href "{link}" _blank')
        self.lines.append("        end")
        self.styles += [
            f"    classDef color{number} stroke:{dark}",
            f"    style file{number} fill:{light},stroke:{light},color:{dark}",
        ]

    def box(self, step: PlacedPiece, usual: str | None):
        piece = step.piece
        lines = [f"<b>{type(piece).__name__}</b>"]
        if what := _sentence(type(piece)):
            lines.append(self.say(what))
        drawn = {port for port, _ in _arrows(step, usual)}
        lines += [
            self.say("Can end here: {}").format(self.outcome(port))
            for port in piece.Output
            if port in step.targets and port not in drawn
        ]
        if piece.possible_models:
            models = self.say(", ").join(map(self.say, piece.possible_models))
            lines.append(self.say("Models: {}").format(models))
        return "<br>".join(lines)

    def outcome(self, port: str):
        return self.say(port.replace("_", " "))


def _usual_path(steps: Steps, name: str):
    path = {}
    while name in steps:
        step = steps[name]
        port = step.piece.usual
        if len(step.targets) == 1:
            (port,) = step.targets
        if port is None or port not in step.targets:
            break
        path[name] = port
        name = step.targets[port]
    return path


def _arrows(step: PlacedPiece, usual: str | None):
    """Keep an end on the usual path visible even beside continuing arrows."""
    arrows = [
        (port, step.targets[port])
        for port in step.piece.Output
        if port in step.targets
    ]
    if usual and step.targets[usual] == "end":
        return arrows
    later = [row for row in arrows if row[1] != "end"]
    return later or arrows


def _by_file(steps: Steps):
    files = {
        name: Path(inspect.getfile(type(step.piece))).resolve()
        for name, step in steps.items()
    }
    order = list(dict.fromkeys(files.values()))
    names = sorted(steps, key=lambda name: order.index(files[name]))
    return groupby(names, key=files.__getitem__)


def _sentence(thing: object):
    """Return the first sentence of a docstring, without its full stop."""
    text = getattr(thing, "__doc__", None) or ""
    first = text.partition("\n\n")[0].partition(". ")[0]
    return " ".join(first.split()).removesuffix(".")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("words", nargs="?", type=Path)
    parser.add_argument("--folder", type=Path)
    options = parser.parse_args()
    with operator_diagnostics():
        site = load(
            ExtensionSettings(),
            options.folder,
            literal=literal_search_enabled(),
        )
    words = read_yaml(options.words, dict) if options.words else None
    print(picture(site.steps, site.summary, words))
    for line in site.missing_rows():
        print(f"%% {line}")
