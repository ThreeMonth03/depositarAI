"""A step that a site puts into its own flow, in the language of the page."""

from typing import ClassVar

from depositarai.api.conversation.flow import (
    MessagePiece,
    Request,
    TurnResponse,
)


class Welcome(MessagePiece[Request]):
    """Greet the visitor and end the turn."""

    Input = Request
    Output: ClassVar[dict[str, type]] = {"sent": TurnResponse}

    async def run(self, turn, value):
        text = "A" if turn.locale == "en" else "B"
        return "sent", turn.response(
            "clarification_required", "", followup_notice=text
        )
