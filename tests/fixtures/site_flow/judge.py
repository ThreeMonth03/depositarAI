"""A site judges messages itself and calls each one unsuitable."""

from typing import ClassVar

from depositarai.api.conversation.flow import Piece
from depositarai.api.conversation.message import Judged, Read
from depositarai.api.conversation.wire.turn_replies import TurnResponse


class Refuse(Piece):
    Input = Read
    Output: ClassVar = {"judged": Judged, "refused": TurnResponse}

    async def run(self, turn, value):
        turn.verdicts["second_opinion"] = "nothing"
        turn.let_through = False
        return "judged", Judged(value, ())
