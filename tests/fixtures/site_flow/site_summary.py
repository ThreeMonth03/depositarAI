"""A site changes the steps of the summary."""

from typing import ClassVar

from depositarai.api.conversation.flow import Piece
from depositarai.api.conversation.overview.ask import Drafts, Records


class Writer(Piece):
    Input = Records
    Output: ClassVar = {"written": Drafts}

    async def run(self, turn, value):
        return "written", Drafts(value, {"model_http_ms": 0})


class Translate(Piece):
    Input = Drafts
    Output: ClassVar = {"translated": Drafts}

    async def run(self, turn, value):
        output = (
            '{"datasets":[{"source":1,"contains":"收錄水溫","match":"yes"}]}'
        )
        result = {**value.result, "visible_output": output}
        return "translated", Drafts(value.records, result)
