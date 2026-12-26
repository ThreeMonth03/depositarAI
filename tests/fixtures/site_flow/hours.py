"""A site answers every message itself."""

from typing import ClassVar

from depositarai.api.conversation.flow import Piece, Request, TurnResponse


class Hours(Piece):
    Input = Request
    Output: ClassVar = {"answered": TurnResponse}

    async def run(self, turn, value):
        return "answered", turn.answer(
            "Open", agent="hours", zh="營業時間", en="Hours"
        )
