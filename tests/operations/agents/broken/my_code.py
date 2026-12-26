"""An agent and a step whose constructors fail."""

from depositarai.api.conversation.flow import Piece
from depositarai.extension import Agent


class Counter(Agent):
    """Refuse a setting."""

    def __init__(self):
        raise ValueError("wrong setting")


class Stop(Piece):
    """Miss a file."""

    def __init__(self):
        raise OSError("missing file")

    async def run(self, turn, value):
        """Never run."""
