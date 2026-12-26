"""A site answers every message itself."""

from typing import ClassVar

from depositarai.api.conversation.context import TurnContext
from depositarai.api.conversation.flow import (
    MessagePiece,
    Request,
    TurnResponse,
)


class Hours(MessagePiece[Request]):
    Input = Request
    Output: ClassVar = {"answered": TurnResponse}

    async def run(self, turn: TurnContext, value: Request):
        return "answered", turn.answer(
            "Open", agent="hours", zh="營業時間", en="Hours"
        )
