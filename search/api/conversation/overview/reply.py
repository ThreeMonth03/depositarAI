"""Fill spare sentence slots and assemble worker and HTTP replies."""

import logging
import re
import time
import unicodedata

from ...shared.admission import Slots
from ...shared.backend import BackendFailure
from ...shared.stages import current_trace
from ..public_replies import OverviewResponse
from ..translation import needs_translation
from .evidence import _content_words, _require_eligible
from .sentences import (
    MAX_SENTENCE_CHARS,
    MAX_SENTENCES,
    _checked_sentence,
    _fold,
    _normalized,
)

# Keep request failures in the conversation engine log category.
_COORDINATION_LOGGER = logging.getLogger("search.api.conversation.engine")

# One planner generation with a short prompt; well under the turn deadline.
OVERVIEW_DEADLINE_S = 30


class OverviewEngine:
    """Run one bounded overview without holding a turn's admission slot."""

    def __init__(self, settings, backend, *, slots=None):
        self.settings, self.backend = settings, backend
        self.slots = slots if slots is not None else Slots(1)

    async def overview(self, request, request_id):
        async with self.slots.claim():
            start = time.monotonic()
            try:
                value = await self.backend.call(
                    "conversation_overview",
                    _worker_payload(request),
                    OVERVIEW_DEADLINE_S,
                )
                reply = OverviewResponse(
                    status=value["status"],
                    sentences=value["sentences"],
                    revision=self.settings.revision,
                    timing_ms={
                        **value.get("timing_ms", {}),
                        "overview_model": value["model_ms"],
                        "total": round((time.monotonic() - start) * 1000, 3),
                    },
                )
                if reply.sentences:
                    _require_eligible(request.dataset_ids, self.settings)
                return reply
            except (BackendFailure, KeyError, TypeError, ValueError) as error:
                # Model output and adapter diagnostics stay private.
                _COORDINATION_LOGGER.warning(
                    "overview_failed request_id=%s kind=%s",
                    request_id,
                    type(error).__name__,
                )
                return OverviewResponse(
                    status="unavailable",
                    sentences=[],
                    revision=self.settings.revision,
                    timing_ms={
                        "total": round((time.monotonic() - start) * 1000, 3)
                    },
                )


def _worker_payload(request):
    payload = request.model_dump(exclude={"locale", "submitted_query"})
    if request.output_language is None:
        if request.locale == "en" or needs_translation(
            request.submitted_query or request.query
        ):
            payload["output_language"] = "en"
        elif request.locale is not None:
            payload["output_language"] = request.locale
    return payload


MAX_FALLBACK_SENTENCES = 2
_LANGUAGE_LABELS = {
    "de": ("德文", "German"),
    "en": ("英文", "English"),
    "es": ("西班牙文", "Spanish"),
    "fr": ("法文", "French"),
    "id": ("印尼文", "Indonesian"),
    "ja": ("日文", "Japanese"),
    "ko": ("韓文", "Korean"),
    "nl": ("荷蘭文", "Dutch"),
    "ru": ("俄文", "Russian"),
    "th": ("泰文", "Thai"),
    "vi": ("越南文", "Vietnamese"),
    "zh": ("中文", "Chinese"),
}
_LANGUAGE_CODE = re.compile(
    r"([a-z]{2})(?:[-_][a-z]{4})?(?:[-_](?:[a-z]{2}|[0-9]{3}))?",
    re.IGNORECASE | re.ASCII,
)
_TITLE_PUNCTUATION = frozenset("-－()（）,，、:：.．。\"＂'＇“”‘’「」『』")
# Even allowed punctuation can join the parts of a host, filename or address.
_FALLBACK_SENSITIVE = re.compile(
    r"[^\W_]\.[^\W_]|(?a:[a-z]。[a-z])|::"
    r"|\b\d(?:[ ()-]*\d){6,}\b"
    r"|\b(?:bearer|basic|authorization|cookie|(?:api|private)[ -]?key|"
    r"pass(?:word|wd|phrase)|token|secret|credentials?)\b"
    r"|\bsk-|密碼|密码|憑證|凭证|權杖",
    re.IGNORECASE,
)


def _english_list(labels):
    if len(labels) == 1:
        return labels[0]
    return f"{', '.join(labels[:-1])} and {labels[-1]}"


def _language_label(languages, *, english):
    labels = (
        _LANGUAGE_LABELS.get(match[1].lower())
        for code in languages
        if (match := _LANGUAGE_CODE.fullmatch(code))
    )
    names = list(dict.fromkeys(label[english] for label in labels if label))
    if english and names:
        return _english_list(names)
    return "與".join(names)


def _fallback_title_character(char):
    category = unicodedata.category(char)
    return (
        (char.isalpha() and not char.isnumeric())
        or category == "Zs"
        or char in _TITLE_PUNCTUATION
        # Keep orthographic marks without allowing overlays such as a slash.
        or (category in {"Mn", "Mc"} and unicodedata.combining(char) != 1)
    )


def _fallback_title(title, *, allow_digits):
    checked = _normalized(title)
    if (
        not any(char.isalpha() for char in checked)
        or not all(
            _fallback_title_character(char)
            or (allow_digits and char.isdecimal())
            for char in title + checked
        )
        or _FALLBACK_SENSITIVE.search(checked)
    ):
        return None
    return title.strip()


def _metadata_sentence(dataset, source, formats, *, allow_digits, english):
    title = _fallback_title(dataset["title"], allow_digits=allow_digits)
    names = sorted(formats - {"URL"})
    if title is None or not names:
        return None
    text = (
        f"Dataset “{title}” provides {_english_list(names)}."
        if english
        else f"資料集〈{title}〉提供 {'、'.join(names)}。"
    )
    return {"text": text, "sources": [source]}


def _with_language_label(sentence, language, evidence, question, *, english):
    if not language:
        return sentence
    base = sentence["text"]
    text = (
        f"{language} {base[0].lower()}{base[1:]}"
        if english
        else language + base
    )
    if len(text) > MAX_SENTENCE_CHARS:
        return sentence
    [source] = sentence["sources"]
    # The label comes from the cited catalog entry. Only the added label
    # needs this evidence, since the unlabelled sentence already passed.
    labelled_evidence = evidence.copy()
    item = evidence[source - 1]
    labelled_evidence[source - 1] = item._replace(
        text=f"{item.text} {language}",
        folded=f"{item.folded} {_fold(language)}",
        words=item.words | _content_words(_fold(language)),
    )
    checked, _ = _checked_sentence(
        {"text": text, "sources": [source]},
        labelled_evidence,
        question,
        english=english,
    )
    return checked


def _prioritize_drafts(checked, eligible):
    eligible = set(eligible)
    covered = set()
    kept, deferred = [], []
    for index, (sentence, _) in enumerate(checked):
        if sentence is None:
            continue
        sources = set(sentence["sources"])
        if eligible - covered and sources <= covered:
            deferred.append(index)
        else:
            kept.append(index)
            covered.update(sources)
    if eligible <= covered:
        return sorted(kept + deferred), []
    return kept, deferred


def _fill_from_metadata(
    sentences,
    datasets,
    evidence,
    question,
    sources,
    load_dataset_languages,
    confirmed_sources,
    *,
    english,
):
    cited = {
        source for sentence in sentences for source in sentence["sources"]
    }
    limit = min(MAX_SENTENCES, len(sentences) + MAX_FALLBACK_SENTENCES)
    dataset_languages = None
    for source in sources:
        if len(sentences) == limit:
            break
        if source in cited:
            continue
        draft = _metadata_sentence(
            datasets[source - 1],
            source,
            evidence[source - 1].formats,
            allow_digits=confirmed_sources is not None,
            english=english,
        )
        sentence, _ = _checked_sentence(
            draft, evidence, question, english=english
        )
        if sentence is None:
            continue
        if dataset_languages is None:
            dataset_languages = (
                load_dataset_languages() if load_dataset_languages else {}
            )
        language = _language_label(
            dataset_languages.get(source, ()), english=english
        )
        sentence = _with_language_label(
            sentence, language, evidence, question, english=english
        )
        if sentence is None:
            continue
        sentences.append(sentence)


def _require_confirmed_citation(sentences, confirmed_sources):
    if confirmed_sources is None or any(
        source in confirmed_sources
        for sentence in sentences
        for source in sentence["sources"]
    ):
        return sentences
    if (trace := current_trace.get()) is not None:
        trace.suppress_overview()
    return []


def _model_unavailable(timing):
    return {
        "status": "unavailable",
        "sentences": [],
        "model_ms": 0.0,
        "timing_ms": timing,
    }


def _worker_reply(sentences, model_ms, timing):
    return {
        "status": "ok" if sentences else "none",
        "timing_ms": timing,
        "sentences": sentences,
        "model_ms": round(model_ms, 3),
    }
