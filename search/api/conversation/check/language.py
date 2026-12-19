"""Check language conditions and bilingual topic eligibility."""

import re
from dataclasses import replace

from pydantic import ValidationError

from .. import cues, extract
from .. import notices as condition_notices
from ..catalog_edits import CatalogEdit, CatalogInclude
from ..commit import ChoiceTurn, replace_plan_topic
from ..planner_models import CatalogConditionPlan, TurnPlan
from ..translation import needs_translation
from . import language_cues
from . import topic as topic_check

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


_HAN = re.compile(r"[\u3400-\u9fff\uf900-\ufaff\U00020000-\U000323af]")
_LATIN = re.compile("[A-Za-z]")
_WORD = re.compile(r"[^\W_]+")
_QUESTION_START = re.compile(r"^(?:where|what|which|how)\b\s*", re.I)


async def ground_english_subject(plan, request, text, translate):
    """Use the latest turn's English words for the primary search topic."""
    query, proposed = request.query, plan.topic
    if (
        not proposed
        or not _HAN.search(proposed)
        or not _LATIN.search(query)
        or _HAN.search(query)
        or isinstance(request, ChoiceTurn)
    ):
        return plan
    subject = _english_subject_quote(plan, query)
    if not subject:
        forms = await translate(proposed)
        subject = next(
            (form for form in forms if _words_grounded(form, query)), ""
        )
    if not subject:
        subject = next(topic_check.stated_search_subjects(query), "")
    if not subject:
        subject = _QUESTION_START.sub("", extract.topic_residual(text).strip())
    subject = (
        topic_check.clean_subject(topic_check.strip_stated_places(subject))
        or subject
    )
    return (
        replace_plan_topic(
            plan, subject, topic_zh=_chinese_form(request, proposed)
        )
        if subject
        else plan
    )


def _english_subject_quote(plan, query):
    decision = getattr(plan.decisions, "subject", None)
    if (
        not decision
        or decision.operation != "set"
        or decision.source != "turn"
        or not decision.text
        or decision.text.casefold() not in query.casefold()
    ):
        return ""
    phrase = cues.search_request_object(decision.text) or decision.text
    subject = topic_check.clean_subject(extract.coverage_subject(phrase))
    return subject if topic_check.comparison_subject(subject).strip() else ""


def _words_grounded(form, query):
    words = _WORD.findall(form.casefold())
    return bool(
        words
        and topic_check.clean_subject(topic_check.comparison_subject(form))
        and set(words) <= set(_WORD.findall(query.casefold()))
    )


def _chinese_form(request, proposed):
    previous = request.previous_search
    old = (request.state.topic, previous.query_zh if previous else None)
    return proposed if proposed not in old else None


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
