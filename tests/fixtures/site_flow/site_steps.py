"""A site puts one step between two of ours and replaces another."""

from typing import ClassVar

from depositarai.api.conversation.flow import Piece
from depositarai.api.conversation.message import Judged, Read
from depositarai.api.conversation.turn.roles import KINDS


class Review(Piece):
    Input = Read
    Output: ClassVar = {"reviewed": Read}

    async def run(self, turn, value):
        turn.backend.reviewed = value
        return "reviewed", value


class Decide(Piece):
    Input = Read
    Output: ClassVar = {"judged": Judged}

    async def run(self, turn, value):
        assert value is turn.backend.reviewed
        turn.verdicts["second_opinion"] = "data"
        return "judged", Judged(value, KINDS)
