"""Check every order in which a question can be sent and sent again."""

import asyncio
from unittest.mock import patch

import pytest

from depositarai.website_backend.sessions import SessionError, Sessions
from depositarai.website_backend.upstream import UpstreamError

from .resending_site import GUEST, MemorySite
from .resent_questions import (
    RULES,
    WITNESSES,
    World,
    rule_broken_at_the_end,
    walk,
)

check_turn = Sessions.check_turn


def _check_busy_first(store, session, version):
    if session.busy:
        raise SessionError(429, "session_busy")
    check_turn(store, session, version)


def _check_only_the_version(store, session, version):
    if version != session.version:
        raise SessionError(409, "session_changed")


# For each rule, a mistake and a short order that shows it. The first three
# happened once.
MISTAKES = {
    # The site told the page to send a charged question again.
    "a charged question never starts again": (
        "send, claim 1, charge 1, release 1, look up",
        lambda: patch.object(
            UpstreamError,
            "charged",
            property(lambda _: False, lambda *_: None),
            create=True,
        ),
    ),
    # The page sent a question again after its reply got lost. Only this check
    # kept it from running.
    "a lost reply changes nothing": (
        "send, claim 1, charge 1, commit 1, lose the reply, "
        "send again, claim 1",
        lambda: patch.object(Sessions, "check_turn"),
    ),
    # The store in memory let an outdated question wait.
    "both stores give the same answers": (
        "send, send again, claim 1, charge 1, commit 1, "
        "send, claim 2, claim 1",
        lambda: patch.object(Sessions, "check_turn", _check_busy_first),
    ),
    "only the holder of the lease saves or releases": (
        "send, send, claim 1, claim 2",
        lambda: patch.object(Sessions, "check_turn", _check_only_the_version),
    ),
    "nothing of the old search comes back": (
        "send, New search, look up",
        lambda: patch.object(Sessions, "delete"),
    ),
}


def test_every_order_keeps_the_rules_in_memory():
    async def run():
        met = set()
        for owner in (GUEST, None):
            world = World(late_workers=False, guest=owner is not None)
            met |= await walk(world, lambda: MemorySite(owner))
        return met

    assert asyncio.run(run()) == set(WITNESSES)


@pytest.mark.parametrize("rule", RULES)
def test_a_mistake_breaks_its_rule(rule):
    order, mistake = MISTAKES[rule]
    world = World(late_workers=False, guest=True)

    def broken_rule():
        return asyncio.run(
            rule_broken_at_the_end(world, lambda: MemorySite(GUEST), order)
        )

    assert broken_rule() is None
    with mistake():
        assert broken_rule() == rule
