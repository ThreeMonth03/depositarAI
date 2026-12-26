"""A site judges messages itself and calls each one unsuitable."""

from typing import ClassVar

from depositarai.api.conversation.context import TurnContext
from depositarai.api.conversation.flow import MessagePiece
from depositarai.api.conversation.message import Judged, MessageReading
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import TurnRequest


class Refuse(MessagePiece[MessageReading, TurnRequest]):
    Input = MessageReading
    Output: ClassVar = {"judged": Judged, "refused": TurnResponse}

    async def run(self, turn: TurnContext[TurnRequest], value: MessageReading):
        turn.verdicts["second_opinion"] = "nothing"
        turn.let_through = False
        return "judged", Judged(value, ())
