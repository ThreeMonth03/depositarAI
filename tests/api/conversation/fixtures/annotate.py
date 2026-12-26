"""A step of a site that writes a line below the summary."""

from typing import ClassVar

from depositarai.api.conversation.flow import MessagePiece
from depositarai.api.conversation.wire.turn_replies import TurnResponse


class Count(MessagePiece):
    Input = TurnResponse
    Output: ClassVar[dict[str, type]] = {"done": TurnResponse}

    async def run(self, turn, value):
        if value.search:
            count = str(len(value.search.cards))
            if turn.request.query == "bad":
                return "done", value.model_copy(update={"notices": [count]})
            return "done", value.model_copy(update={"result_note": count})
        return "done", value
