"""Say how many datasets of a list are ours."""

from typing import ClassVar

from depositarai.api.conversation.flow import MessagePiece
from depositarai.api.conversation.wire.turn_replies import TurnResponse

OURS = "org-1"


class CountOurs(MessagePiece):
    """Say how many of the relevant datasets are ours."""

    Input = TurnResponse
    Output: ClassVar = {"counted": TurnResponse}

    async def run(self, turn, value):
        if value.search is None:
            return "counted", value
        # The page shows these at once, and the others after a click.
        relevant = value.search.cards[: value.search.relevant_count]
        count = sum(card.organization_id == OURS for card in relevant)
        note = (
            f"Datasets from our institute in this list: {count}"
            if turn.locale == "en"
            else f"這份清單中，由本院發布的資料集有 {count} 筆"
        )
        return "counted", value.model_copy(update={"result_note": note})
