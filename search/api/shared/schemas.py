"""Strict validation and feedback contracts shared by the API and BFF."""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict

# The website consumes these bounds through the shared serving contract.
# Keep the values aligned with the catalog normalization limits.
DISPLAY_STRING_LIMITS = {
    "notes": 32_768,
    "remarks": 32_768,
    "process_step": 32_768,
    "resource_name": 512,
    "resource_description": 16_384,
    "resource_url": 2_048,
    "list_item": 512,
}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


FeedbackAction = Literal["helpful", "not_helpful", "not_relevant"]


@dataclass(frozen=True)
class Feedback:
    turn_version: int
    rank: int | None
    action: FeedbackAction

    @property
    def target(self) -> str:
        # Zero identifies the answer. Committed card ranks start at one.
        return f"{self.turn_version}:{self.rank or 0}"

    def upsert(
        self, choices: dict[str, FeedbackAction]
    ) -> FeedbackAction | None:
        target = self.target
        previous = choices.get(target)
        choices[target] = self.action
        return previous
