"""Write each summary sentence from catalog facts and the model's words.

The model explains what a dataset holds. The code writes the title, period
and formats from the catalog, so only the explanation needs a check: it is
one sentence about its own record, in the right language, without contact
details or markup, and the record has its numbers and names.
"""

import re
import unicodedata
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

from depositarai.api.conversation.wire.public_replies import (
    MAX_OVERVIEW_SENTENCES,
)
from depositarai.api.shared.stage_contract import OverviewDecision
from depositarai.api.shared.stages import current_trace
from depositarai.catalog.formats import canonical_format

from .evidence import (
    Evidence,
    FieldHit,
    Source,
    SummaryRecord,
    checked_places,
)
from .numbers import _numbers, _supports_numbers, _supports_pair
from .publisher_text import has_contact
from .record_text import _HAN, _LATIN, _fields, _normal
from .rendering import (
    _HIDDEN,
    _explanation,
    _has_lead,
    _short_title,
    sentence,
)

MAX_EXPLANATION_CHARS = 200
# False: an English summary gives a Chinese record no explanation.
EXPLAINS_CHINESE_RECORDS_IN_ENGLISH = True
# A dot in a number or name, or after an initial, does not end a sentence.
_SENTENCE_END = re.compile(r"[。!！?？;；]|(?<!\b[A-Z])\.(?![.A-Za-z0-9])")
# A comma, but not the comma in 1,250.
_CLAUSE_END = re.compile(r"(?<!\d)[,，]|[,，](?!\d)|$")
# Where a phrase of an English clause starts.
_PHRASE = re.compile(
    r"(?:,\s[a-z]+)?\s(?:across|along|around|at|by|for|from|in|near|of|on"
    r"|to|with)\s|[,(](?!\d)"
)
# The verdicts of a dataset that fits the request.
_MATCHES = ("yes", "partly")
_MARKUP = re.compile(
    r"[<>`|#*@\[\]{}\\]|\.\.|://|(?<![a-z0-9])[a-z0-9-]{2,}\.[a-z]{2,}",
    re.IGNORECASE | re.ASCII,
)
_LONG_LATIN_WORD = re.compile(r"[^\W\d_]{4,}")


_Checked = tuple[dict[str, Any], OverviewDecision | None]


def checked_sentences(
    drafts: Sequence[object],
    datasets: Sequence[Mapping[str, Any]],
    request: str,
    *,
    english: bool,
    follow_up: str | None = None,
    confirmed_sources: Sequence[int] | None = None,
):
    """Compose the shown sentences from the model's drafts.

    Record each draft's verdict in the trace and count the reasons.

    :param drafts: the model's list of described datasets, best first.
    :param datasets: the catalog facts of the datasets, in source order.
    :param request: the subject of the request. A sentence may use its names.
    :param follow_up: the words of a follow-up about that subject. The
        formats and years in them come first among the catalog facts.
    :param confirmed_sources: the datasets that meet all applied conditions,
        or None when there were no conditions. They are chosen first, and one
        of them must be shown.
    :return: up to three sentences with text, sources and an optional
        checked field, full matches
        first, and the verdict counts. When the model found no match,
        one sentence describes the closest dataset. A match without an
        explanation is named with its catalog facts.
    """
    checked: list[_Checked] = []
    used = set()
    for draft in map(_entry, drafts):
        source = draft["source"]
        reason: OverviewDecision | None = "invalid_sources"
        if source in range(1, len(datasets) + 1) and source not in used:
            used.add(source)
            record = datasets[source - 1]
            if (
                draft["match"] == "yes"
                and isinstance(record, SummaryRecord)
                and record.relation in {"county_only", "outside", "unknown"}
            ):
                draft["match"] = "partly"
            draft["contains"], reason, citation = _checked_explanation(
                draft["contains"], source, datasets, request, english
            )
            if citation:
                draft["citation"] = citation
        checked.append((draft, reason))
    shown, closest = _select(checked, confirmed_sources)
    shown.sort(key=lambda item: item[0]["match"] != "yes")
    counts = _record_verdicts(checked, shown)
    leads = _leads([draft["match"] for draft, _ in shown])
    sentences = [
        {
            "text": sentence(
                datasets[draft["source"] - 1],
                None if reason else draft["contains"],
                f"{follow_up or ''} {request}",
                english=english,
                lead=lead,
                closest=closest,
                fits=draft["match"] != "no",
            ),
            "sources": [draft["source"]],
            **draft.get("citation", {}),
        }
        for (draft, reason), lead in zip(shown, leads)
    ]
    return sentences, counts


def _leads(matches: Sequence[str]):
    """Name the lead of each sentence: one, before the first partial match.

    The model's "partly" is sometimes too careful, so the lead says "may".
    """
    leads = [""] * len(matches)
    if count := matches.count("partly"):
        some = "all_partly" if count > 1 else "partly"
        leads[matches.index("partly")] = "also" if "yes" in matches else some
    return leads


def _select(
    checked: Sequence[_Checked], confirmed_sources: Sequence[int] | None
):
    """Choose the drafts to show, and whether the one is only the closest.

    A draft with a reason has no text to show. Its dataset is only named.
    """

    def is_confirmed(item: _Checked):
        return confirmed_sources is None or (
            item[0]["source"] in confirmed_sources
        )

    def rank(item: _Checked):
        source, match = item[0]["source"], item[0]["match"]
        # The reranker decides between datasets with the same verdict.
        return not is_confirmed(item), match != "yes", source

    listed = (x for x in checked if x[1] != "invalid_sources")
    ranked = sorted(listed, key=rank)
    matches = [x for x in ranked if x[0]["match"] in _MATCHES]
    closest = [x for x in ranked if x[0]["match"] not in _MATCHES][:1]
    for shown in (matches, closest):
        if shown and is_confirmed(shown[0]):
            return shown[:MAX_OVERVIEW_SENTENCES], shown is closest
    return [], False


def _entry(draft: object):
    """Read one entry of the reply. A missing text costs only the text."""
    entry = draft if type(draft) is dict else {}
    source, text = entry.get("source"), entry.get("contains")
    return {
        "source": source if type(source) is int else None,
        "contains": text if type(text) is str else "",
        "match": entry.get("match"),
    }


def _checked_explanation(
    text: str,
    source: int,
    datasets: Sequence[Mapping[str, Any]],
    request: str,
    english: bool,
) -> tuple[str, OverviewDecision | None, dict[str, str] | None]:
    """Keep evidence only for the part of the explanation that survives."""
    record = datasets[source - 1]
    fields = list(_fields(record))
    words = " ".join(field.text for field in fields)
    if english and not (
        EXPLAINS_CHINESE_RECORDS_IN_ENGLISH or _is_english(words)
    ):
        return "", "wrong_language", None
    text = _first_sentence(text)
    # The length comes first: the other checks are slow on a long text.
    if (
        len(text) > MAX_EXPLANATION_CHARS
        or any(unicodedata.category(char) in _HIDDEN for char in text)
        or _MARKUP.search(text)
        or has_contact(text)
        or _names_another(text, record, datasets)
        or _has_lead(text, english)
    ):
        return "", "invalid_text", None
    # A question about Chiayi cannot put a rainfall record there.
    # Check places before the English name check can accept a word
    # from the question.
    places = checked_places(text, record)
    if places is None:
        return "", "invalid_text", None
    names: list[FieldHit] = []
    if english:
        text = _before_own_names(text, fields, request, places, names)
    text, supporting = _supported_part(text, record, fields, english)
    if not text or _is_dictated(text, words):
        return "", "invalid_text", None
    if not (_is_english(text) if english else _HAN.search(text)):
        return text, "wrong_language", None
    citation = _citation(text, record, supporting, [*places, *names], english)
    return text, None, citation


def _citation(
    text: str,
    record: Mapping[str, Any],
    supporting: set[Source],
    hits: Sequence[FieldHit],
    english: bool,
):
    for hit in hits:
        if hit.end <= len(text):
            supporting.update(hit.sources)
    # The composer can remove a repeated title or an unfinished bracket.
    shown = _explanation(text, _short_title(record["title"]), english)
    fields = {source.field for source in supporting}
    if len(fields) != 1 or shown != text.rstrip(" ,，"):
        return None
    field = fields.pop()
    if field is None:
        return None
    citation = {"field": field}
    if len(supporting) == 1 and (key := next(iter(supporting)).resource_id):
        citation["resource_id"] = key
    return citation


def _first_sentence(text: str):
    """Return the first sentence of a text, in one form of characters."""
    # Chinese punctuation keeps its width.
    text = re.sub(r"[^，：（）]+", lambda part: _normal(part[0]), text)
    line = next(iter(text.strip().splitlines()), "")
    return " ".join(_SENTENCE_END.split(line, maxsplit=1)[0].split())


def _names_another(
    text: str, record: Mapping[str, Any], datasets: Sequence[Mapping[str, Any]]
):
    """Whether a text has the title of another listed dataset."""
    text, own = _letters(text), _letters(record["title"])
    # The record's own title can have the other one in it.
    rest = text.replace(own, " ") if own else text
    titles = (_letters(_short_title(other["title"])) for other in datasets)
    # Ten letters or four Chinese characters. "Map" is an ordinary word.
    return any(
        len(title.encode()) >= 10 and title in (rest if title in own else text)
        for title in titles
    )


def _letters(text: str):
    return re.sub(r"[\W_]+", "", _normal(text).casefold())


def _is_dictated(text: str, record: str):
    """Whether the record puts this text in quotes or after a colon."""
    text = re.escape(_normal(text))
    return re.search(rf"[:「『\"“‘']\s*{text}", record, re.IGNORECASE)


def _is_english(text: str):
    latin = _LONG_LATIN_WORD.findall(_HAN.sub(" ", text))
    # An English sentence about a Chinese record can have long names.
    return len(latin) > len(_HAN.findall(text)) / 4


def _supported_part(
    text: str,
    dataset: Mapping[str, Any],
    fields: Sequence[Evidence],
    english: bool,
):
    """End before the first unsupported clause, keeping only earlier hits."""
    if not _supports_pair(text, fields):
        return "", set()
    record = "\n".join(field.text for field in fields)
    numbers = _numbers(fields)
    # The rank is an integer too, but it is not a fact about the dataset.
    for year in dataset["file_years"]:
        sources = numbers.setdefault(str(year), {})
        # A year parsed from an unlisted file still counts, but the card
        # cannot point to a file name unless its preview has that year.
        if not any(source.field == "filename" for source in sources):
            sources.setdefault(Source(None), set())
    formats = set(map(canonical_format, dataset["formats"]))
    descriptions = [item for item in fields if item.is_description]
    supporting: set[Source] = set()
    start = 0
    for end in _CLAUSE_END.finditer(text):
        part = text[: end.start()]
        clause = text[start : end.start()].strip(" ,，")
        hits: set[Source] = set()
        if not (
            _supports_numbers(part, numbers, hits)
            and _supports_formats(clause, formats, descriptions, hits)
            and _supports_names(part, record, fields, english, hits)
        ):
            return text[:start], supporting
        supporting.update(hits)
        start = end.start()
    return text, supporting


def _supports_names(
    text: str,
    record: str,
    fields: Sequence[Evidence],
    english: bool,
    hits: set[Source],
):
    for name in _other_names(text, english):
        if name not in record:
            return False
        hits.update(item.source for item in fields if name in item.text)
    return True


def _supports_formats(
    clause: str,
    formats: set[str | None],
    descriptions: Sequence[Evidence],
    hits: set[Source],
):
    """An unlisted format needs its wording in the description itself."""
    for word in re.findall(r"[A-Za-z0-9]+", clause):
        fmt = canonical_format(word) or canonical_format(
            word.removesuffix("s")
        )
        if fmt and fmt not in formats:
            # The format alone gives no context for the claim.
            if clause.strip(".").casefold() == word.casefold():
                return False
            matches = {
                item.source
                for item in descriptions
                if clause.casefold()
                in " ".join(_normal(item.text).casefold().split())
            }
            hits.update(matches)
            return bool(matches)
        if fmt:
            hits.add(Source("format"))
    return True


def _other_names(text: str, english: bool):
    """Return the words of a text in another script."""
    return "".join(
        char if char.isalpha() and not _own_character(char, english) else " "
        for char in text
    ).split()


def _latin_words(fields: Sequence[Evidence]):
    known: dict[str, set[Source]] = {}
    for item in fields:
        for word in _LATIN.findall(item.text):
            known.setdefault(word.casefold(), set()).add(item.source)
    return known


def _in_place(name: re.Match[str], places: Sequence[FieldHit]):
    return any(
        place.start <= name.start() and name.end() <= place.end
        for place in places
    )


def _before_own_names(
    text: str,
    fields: Sequence[Evidence],
    request: str,
    places: Sequence[FieldHit],
    names: list[FieldHit],
):
    """End a text before a phrase with a name of the model's own spelling."""
    known = _latin_words(fields)
    requested = {word.casefold() for word in _LATIN.findall(_normal(request))}
    for name in _LATIN.finditer(text):
        if not name[0][0].isupper() or _in_place(name, places):
            continue
        word = name[0].casefold()
        if word in known:
            names.append(FieldHit(name.start(), name.end(), known[word]))
        elif word not in requested:
            starts = [m.start() for m in _PHRASE.finditer(text[: name.end()])]
            text = text[: starts[-1]] if starts else ""
            # "Covers data" says nothing.
            return text if len(text.split()) > 2 else ""
    return text


def _own_character(char: str, english: bool):
    if english:
        return _LATIN.match(char)
    # Big5 has the characters of Traditional Chinese and no simplified form.
    return _HAN.match(char) and char.encode("big5", "ignore")


def _verdicts(
    checked: Sequence[_Checked], shown: Sequence[_Checked]
) -> Iterator[tuple[dict[str, Any], OverviewDecision]]:
    """Pair each draft with its verdict, in the order of the reply."""
    for draft, reason in shown:
        yield draft, "metadata_fallback" if reason else "kept"
    full = len(shown) == MAX_OVERVIEW_SENTENCES
    limit = "sentence_limit" if full else "no_confirmed_source"
    for draft, reason in checked:
        if reason:
            yield draft, reason
        elif (draft, reason) not in shown:
            yield draft, limit if draft["match"] in _MATCHES else "no_match"


def _record_verdicts(checked: Sequence[_Checked], shown: Sequence[_Checked]):
    verdicts = list(_verdicts(checked, shown))
    if (trace := current_trace.get()) is not None:
        trace.overview_input(checked)
        for draft, verdict in verdicts:
            trace.overview_candidate([draft["source"]], verdict)
    return Counter(verdict for _, verdict in verdicts)
