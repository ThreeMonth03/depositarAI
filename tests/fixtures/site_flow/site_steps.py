"""A site puts one step between two of ours and replaces another."""

from typing import ClassVar

from depositarai.api.conversation.context import TurnContext
from depositarai.api.conversation.flow import MessagePiece
from depositarai.api.conversation.message import Judged, MessageReading
from depositarai.api.conversation.turn.roles import KINDS
from depositarai.api.conversation.wire.types import TurnRequest


class Review(MessagePiece[MessageReading, TurnRequest]):
    Input = MessageReading
    Output: ClassVar = {"reviewed": MessageReading}

    async def run(self, turn: TurnContext[TurnRequest], value: MessageReading):
        turn.step_data["reviewed"] = value
        return "reviewed", value


class Decide(MessagePiece[MessageReading, TurnRequest]):
    Input = MessageReading
    Output: ClassVar = {"judged": Judged}

    async def run(self, turn: TurnContext[TurnRequest], value: MessageReading):
        assert value is turn.step_data["reviewed"]
        turn.verdicts["second_opinion"] = "data"
        return "judged", Judged(value, KINDS)
