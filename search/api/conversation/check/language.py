"""Check language conditions and bilingual topic eligibility."""

from .. import cues
from ..condition_state import ChoiceTurn
from ..contract import (
    CatalogConditionPlan,
    CatalogEdit,
    CatalogInclude,
    TurnPlan,
)
from ..translation import needs_translation


def with_dataset_language(plan, code):
    if code is None:
        return plan
    return CatalogConditionPlan.model_validate(
        {
            **plan.model_dump(),
            "language": CatalogEdit(
                include=CatalogInclude(mode="any", values=[code]),
                exclude="clear",
            ),
        }
    )


def without_unapplied_language(topic, found: cues.Cues):
    if found.language:
        return cues.without_language(topic)
    return topic


async def translated_plan(request, plan, found, translate):
    """Return the plan with the Chinese form of its searched topic, and the
    topic's English forms.

    A topic not written in Chinese gets its Chinese form as topic_zh; a
    Chinese topic gets up to three English forms, its translation first.
    Retrieval also searches with them and ranks metadata in the other
    language with the translation (see alternate_queries and
    ranking_queries); the topic, the state and every condition stay as
    planned. The searched topic is the plan's, or the current one for a
    refinement that keeps it. A turn with a place exclusion or
    dataset-language wording uses neither: the translated text cannot be
    checked for the excluded words.
    """
    if isinstance(request, ChoiceTurn) or found.places or found.language:
        return with_topic_zh(plan, None), ()
    topic = plan.topic if plan.topic is not None else request.state.topic
    if not needs_translation(topic):
        return plan, await translate(topic)
    if plan.topic_zh and not needs_translation(plan.topic_zh):
        return plan, ()
    forms = await translate(topic)
    return with_topic_zh(plan, forms[0] if forms else None), ()


def with_topic_zh(plan, topic_zh):
    return TurnPlan.model_validate({**plan.model_dump(), "topic_zh": topic_zh})
