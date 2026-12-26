"""A site leaves out the model's summary."""

from typing import ClassVar

from depositarai.api.conversation.flow import SummaryPiece
from depositarai.api.conversation.overview.ask import Summary
from depositarai.api.conversation.overview.reply import SummaryReply
from depositarai.api.conversation.wire.public_replies import OverviewRequest

seen = []


class Skip(SummaryPiece[OverviewRequest]):
    Input = OverviewRequest
    Output: ClassVar = {"reply": SummaryReply}

    async def run(self, turn: Summary, value: OverviewRequest):
        seen.append(value.query)
        return "reply", SummaryReply(
            status="none", sentences=[], timing_ms={}, model_ms=None
        )
