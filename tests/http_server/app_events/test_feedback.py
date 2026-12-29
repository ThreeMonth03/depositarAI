"""Check feedback ownership and replacement."""

import unittest
from dataclasses import replace

from depositarai.api.shared.schemas import Feedback
from depositarai.website_backend.interactions import (
    AnswerFeedback,
    interaction_proofs,
    record_interaction,
)
from depositarai.website_backend.sessions import SessionError, Sessions

from .fixtures import EVENT, REQUEST_ID


class TurnSignalTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_the_answered_session_accepts_its_feedback(self):
        store = Sessions()
        first, answer = await store.open(None)
        second, other = await store.open(None)
        answer.advance_turn()
        other.advance_turn()
        proof = interaction_proofs(answer, {})["answer"]
        feedback = AnswerFeedback(action="helpful", version=1, proof=proof)
        with self.assertRaises(SessionError):
            await record_interaction(
                None, store, second, None, feedback, REQUEST_ID
            )
        await record_interaction(
            None, store, first, None, feedback, REQUEST_ID
        )


class AppEventTests(unittest.TestCase):
    def test_feedback_only_names_a_previous_choice_on_replacement(self):
        self.assertNotIn("previous_action", EVENT.fields(False))
        changed = replace(EVENT, previous_action="not_helpful")
        self.assertEqual(
            changed.fields(False)["previous_action"], "not_helpful"
        )

    def test_feedback_upsert_is_scoped_to_the_turn_and_target(self):
        choices = {}
        helpful = Feedback(1, None, "helpful")
        self.assertIsNone(helpful.upsert(choices))
        self.assertEqual(helpful.upsert(choices), "helpful")
        self.assertIsNone(Feedback(2, None, "helpful").upsert(choices))
        self.assertIsNone(Feedback(1, 1, "not_relevant").upsert(choices))
        self.assertIsNone(Feedback(1, 2, "not_relevant").upsert(choices))
        changed = Feedback(1, None, "not_helpful")
        self.assertEqual(changed.upsert(choices), "helpful")
        self.assertEqual(
            choices,
            {
                "1:0": "not_helpful",
                "2:0": "helpful",
                "1:1": "not_relevant",
                "1:2": "not_relevant",
            },
        )
