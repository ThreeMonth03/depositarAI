"""Check proposed conversation actions and conditions."""

from dataclasses import dataclass

from ...shared.stages import ConditionOutcome


@dataclass(frozen=True)
class ConditionResult:
    field: str
    outcome: ConditionOutcome
    labels: tuple[str, ...] = ()
