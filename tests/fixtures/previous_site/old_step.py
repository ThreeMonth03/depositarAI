from typing import ClassVar

from depositarai.api.conversation.context import TurnContext
from depositarai.api.conversation.flow import MessagePiece
from depositarai.api.conversation.wire.types import TurnRequest


class Tidy(MessagePiece[TurnRequest, TurnRequest]):
    Input = TurnRequest
    Output: ClassVar = {"ready": TurnRequest}

    async def run(self, turn: TurnContext[TurnRequest], value: TurnRequest):
        query = " ".join(value.query.split())
        return "ready", value.model_copy(update={"query": query})
