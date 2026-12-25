import re
from collections import deque
from collections.abc import Iterable

ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
SUCCESS = re.compile(r"[\w .:/-]*\b(?:passed|skipped)\.?", re.I)
TAIL_SIZE = 15


def clean(line: str) -> str:
    line = ANSI.sub("", line).rstrip()
    if line.lstrip().startswith("CI_TEST_") or SUCCESS.fullmatch(line):
        return ""
    return line[:300]


def failure(lane: str, lines: Iterable[str]) -> str:
    tail = deque(maxlen=TAIL_SIZE)
    if lane not in {"public-diff", "secret-scan"}:
        tail.extend(filter(None, lines))
    command = f'make ci-dev LANES="{lane}"'
    fence = "~~~" if any("```" in line for line in tail) else "```"
    return "\n".join(("", fence, lane, *tail, command, fence, ""))
