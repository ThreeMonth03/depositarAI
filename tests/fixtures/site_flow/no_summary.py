"""A site leaves out the model's summary."""

from typing import ClassVar

from depositarai.api.conversation.flow import Piece
from depositarai.api.conversation.overview.reply import WorkerReply
from depositarai.api.conversation.wire.public_replies import OverviewRequest

seen = []


class Skip(Piece):
    Input = OverviewRequest
    Output: ClassVar = {"reply": WorkerReply}

    async def run(self, turn, value):
        seen.append(value.query)
        return "reply", WorkerReply("none", {})
