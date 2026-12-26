"""A site changes the steps of the summary."""

from typing import ClassVar

from depositarai.api.conversation.flow import SummaryPiece
from depositarai.api.conversation.overview.ask import (
    Summary,
    SummaryDrafts,
    SummaryRecords,
)


class Writer(SummaryPiece[SummaryRecords]):
    Input = SummaryRecords
    Output: ClassVar = {"written": SummaryDrafts}

    async def run(self, turn: Summary, value: SummaryRecords):
        return "written", SummaryDrafts(value, {"model_http_ms": 0})


class Translate(SummaryPiece[SummaryDrafts]):
    Input = SummaryDrafts
    Output: ClassVar = {"translated": SummaryDrafts}

    async def run(self, turn: Summary, value: SummaryDrafts):
        output = (
            '{"datasets":[{"source":1,"contains":"收錄水溫","match":"yes"}]}'
        )
        result = {**value.result, "visible_output": output}
        return "translated", SummaryDrafts(value.records, result)
