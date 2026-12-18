"""Check language conditions and bilingual topic eligibility."""

from dataclasses import replace

from pydantic import ValidationError

from .. import cues
from .. import notices as condition_notices
from ..catalog_edits import CatalogEdit, CatalogInclude
from ..commit import ChoiceTurn
from ..planner_models import CatalogConditionPlan, TurnPlan
from ..translation import needs_translation
from . import language_cues

LANGUAGE_NAMES = {
    code: name for name, code in language_cues.POSITIVE_LANGUAGE_CODES.items()
}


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


def with_recovered_language(turn, code):
    if code is None:
        return turn
    try:
        return replace(turn, plan=with_dataset_language(turn.plan, code))
    except ValidationError:
        return replace(turn, notices=[*turn.notices, language_omission(code)])


def language_omission(code):
    return condition_notices.omitted_notice([LANGUAGE_NAMES[code]])


def without_unapplied_language(topic, found: cues.Cues):
    if found.language:
        return language_cues.without_language(topic)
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
