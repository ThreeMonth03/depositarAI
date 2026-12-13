"""Validated release settings for AI turn and runner capacity."""

from dataclasses import dataclass
import os


TURN_SLOTS = 1
MAX_TURN_SLOTS = 4
TURN_SLOTS_ENV = "SEARCH_API_TURN_SLOTS"
CONCURRENCY_FIELD = "ai_concurrency"


def turn_capacity(value):
    if type(value) is not int or not TURN_SLOTS <= value <= MAX_TURN_SLOTS:
        raise ValueError("invalid AI turn slots")
    return value


def configured_turn_capacity():
    return turn_capacity(int(os.environ.get(TURN_SLOTS_ENV, TURN_SLOTS)))


@dataclass(frozen=True)
class AIConcurrency:
    """Product limits for the single API worker and its attached runners."""

    max_inflight_turns: int = TURN_SLOTS
    scope_slots: int = 1
    answer_slots: int = 1
    scope_ollama_parallel: int = 1
    answer_ollama_parallel: int = 1

    def __post_init__(self):
        turn_capacity(self.max_inflight_turns)
        for slots, parallel in (
            (self.scope_slots, self.scope_ollama_parallel),
            (self.answer_slots, self.answer_ollama_parallel),
        ):
            if (
                type(slots) is not int
                or type(parallel) is not int
                or not 1 <= slots <= parallel <= 2
            ):
                raise ValueError("invalid AI model slots")

    @classmethod
    def parse(cls, value):
        if type(value) is not dict or value.keys() - cls.__dataclass_fields__:
            raise ValueError("invalid AI concurrency fields")
        return cls(**value)

    def plan(self):
        defaults = AIConcurrency()
        return {
            field: value
            for field, value in vars(self).items()
            if value != getattr(defaults, field)
        }

    def api_environment(self):
        return {
            env: str(value)
            for env, value in (
                (TURN_SLOTS_ENV, self.max_inflight_turns),
                ("SEARCH_API_SCOPE_SLOTS", self.scope_slots),
                ("SEARCH_API_ANSWER_SLOTS", self.answer_slots),
            )
            if value != 1
        }

    def ollama_parallel(self, service):
        return {
            "scope-model": self.scope_ollama_parallel,
            "answer-model": self.answer_ollama_parallel,
        }[service]
