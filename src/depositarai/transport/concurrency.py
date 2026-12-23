"""How many searches one API process runs at the same time."""

import os

TURN_SLOTS = 1
MAX_TURN_SLOTS = 4
TURN_SLOTS_ENV = "SEARCH_API_TURN_SLOTS"


def turn_capacity(value):
    if type(value) is not int or not TURN_SLOTS <= value <= MAX_TURN_SLOTS:
        raise ValueError("invalid AI turn slots")
    return value


def configured_turn_capacity():
    return turn_capacity(int(os.environ.get(TURN_SLOTS_ENV, TURN_SLOTS)))
