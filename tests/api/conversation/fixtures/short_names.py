"""Write out the short names of projects in a question."""

import re
from typing import ClassVar

from depositarai.api.conversation.flow import MessagePiece, SummaryPiece
from depositarai.api.conversation.wire.public_replies import OverviewRequest
from depositarai.api.conversation.wire.types import TurnRequest

NAMES = {"WQ-7": "water quality monitoring"}


def written_out(request):
    """Return the request with the long names, or as it was."""
    query = request.query
    for short, long in NAMES.items():
        # Chinese can stand beside a name, but WQ-70 is another project.
        name = rf"(?<![A-Za-z0-9-]){re.escape(short)}(?![A-Za-z0-9-])"
        query = re.sub(name, long, query)
    try:
        return type(request).model_validate(
            {**request.model_dump(), "query": query}
        )
    except ValueError:
        return request  # Too long: use the words as typed.


class ForSearch(MessagePiece):
    """Search for the long name of a project."""

    Input = TurnRequest
    Output: ClassVar = {"written_out": TurnRequest}

    async def run(self, turn, value):
        return "written_out", written_out(value)


class ForSummary(SummaryPiece):
    """Let the AI summary read the long name too."""

    Input = OverviewRequest
    Output: ClassVar = {"written_out": OverviewRequest}

    async def run(self, turn, value):
        return "written_out", written_out(value)
