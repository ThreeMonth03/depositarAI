"""Write each summary sentence from catalog facts and the model's words.

The model explains what a dataset holds. The code writes the title, period
and formats from the catalog, so only the explanation needs a check: it is
one sentence about its own record, in the right language, without contact
details or markup, and the record has its numbers and names.
"""

import calendar
import json
import re
import unicodedata
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from itertools import combinations, pairwise
from typing import Any

from depositarai.api.conversation.dates.calendar_eras import (
    _DIGITS,
    _ROC,
    _gregorian_year,
    number,
)
from depositarai.api.conversation.dates.calendar_eras import (
    _NUMBER as _YEAR_NUMBER,
)
from depositarai.api.conversation.dates.calendar_masking import (
    _MEASUREMENT_UNIT,
)
from depositarai.api.conversation.wire.public_replies import (
    MAX_OVERVIEW_SENTENCE_CHARS,
    SourceField,
)
from depositarai.api.retrieval.metadata import coverage_status
from depositarai.api.shared.stage_contract import OverviewDecision
from depositarai.api.shared.stages import current_trace
from depositarai.catalog.formats import canonical_format
from depositarai.catalog.names import one_of, read_names, word_key
from depositarai.catalog.search_terms import _JOINING, literal_text

from .evidence import (
    Evidence,
    FieldHit,
    Preview,
    Source,
    SummaryRecord,
    checked_places,
    description_evidence,
)
from .publisher_text import clean_publisher_label, has_contact

MAX_SENTENCES = 3
MAX_EXPLANATION_CHARS = 200
MAX_FORMATS = 3
# False: an English summary gives a Chinese record no explanation.
EXPLAINS_CHINESE_RECORDS_IN_ENGLISH = True
# About one line of the summary panel. The card shows the whole title.
_TITLE_COLUMNS = 80

_NUMBER_WORDS = {
    word_key(word): value
    for word, (value,) in read_names(
        "number",
        {str(n) for n in range(1, 21)},
    )["names"].items()
    if value != "1"
}
_NUMBER_NAMES = one_of(_NUMBER_WORDS)
# "One" and 一 are also articles.
_NUMBER = re.compile(
    r"(?P<sign>(?:(?<![a-z\d])(?<!\d )[-−]|負) *)?"
    rf"(?:(?P<roc>{_ROC}\s*(?P<year>{_YEAR_NUMBER}))(?!\d)"
    r"|(?P<digits>(?:\d+|\.\d+)(?:[.,]\d+)*)"
    rf"|\b(?:{_NUMBER_NAMES})\b"
    r"|(?!一(?![〇零一二三四五六七八九十百千萬]))"
    r"[〇零一二三四五六七八九十廿卅百千萬兩]+)",
    re.IGNORECASE,
)
_GROUPED = re.compile(r"[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?")
_UNIT = re.compile(rf"\s*({_MEASUREMENT_UNIT})", re.IGNORECASE)
# A dot in a number or name, or after an initial, does not end a sentence.
_SENTENCE_END = re.compile(r"[。!！?？;；]|(?<!\b[A-Z])\.(?![.A-Za-z0-9])")
# A comma, but not the comma in 1,250.
_CLAUSE_END = re.compile(r"(?<!\d)[,，]|[,，](?!\d)|$")
# Where a phrase of an English clause starts.
_PHRASE = re.compile(
    r"(?:,\s[a-z]+)?\s(?:across|along|around|at|by|for|from|in|near|of|on"
    r"|to|with)\s|[,(](?!\d)"
)
# An opening bracket without its end reads like a mistake.
_OPEN_BRACKET = re.compile(r"(?<=.)[(（][^)）]*$")
# The verdicts of a dataset that fits the request.
_MATCHES = ("yes", "partly")
_YEAR = re.compile(r"(?<!\d)(?:1[5-9]|20)\d\d(?!\d)")
_MARKUP = re.compile(
    r"[<>`|#*@\[\]{}\\]|\.\.|://|(?<![a-z0-9])[a-z0-9-]{2,}\.[a-z]{2,}",
    re.IGNORECASE | re.ASCII,
)
# Controls, bidirectional overrides, private use and unassigned characters.
_HIDDEN = frozenset({"Cc", "Cf", "Co", "Cs", "Cn"})
_HAN = re.compile(r"[\u3400-\u9fff\U00020000-\U0003ffff]")
_LATIN = re.compile(r"[A-Za-z\u00c0-\u024f\u1e00-\u1eff]+")
_LONG_LATIN_WORD = re.compile(r"[^\W\d_]{4,}")
# Inside a title, marks that look like the quotes around it.
_TITLE_QUOTES = str.maketrans(
    '“”„‟"〝〞〟❝❞〈〉⟨⟩❬❭', "‘’‘‘'‘’’‘’「」「」「」"
)

_ENGLISH = {
    "title": "“{}”",
    "untitled": "this dataset",
    "gap": " ",
    "closest": "The closest match is ",
    "which": ", which ",
    "doubt": ", but it doesn’t seem to fit your request exactly.",
    "it": " It ",
    "partly": "This may only partly match your request: ",
    "all_partly": "These may only partly match your request: ",
    "also": "Also related: ",
    "end": ".",
}
_CHINESE = {
    "title": "〈{}〉",
    "untitled": "這個資料集",
    "gap": "",
    "closest": "最接近的是",
    "which": "，",
    "doubt": "，但看起來不完全符合你的需求。",
    "it": "這筆資料",
    "partly": "這筆資料可能只符合部分需求：",
    "all_partly": "以下資料可能只符合部分需求：",
    "also": "另外可參考：",
    "end": "。",
}
_LEADS = ("closest", "partly", "all_partly", "also")


_Checked = tuple[dict[str, Any], OverviewDecision | None]


def absent_words(request: str, dataset: Mapping[str, Any]):
    """Return the parts of a request that a record in its script lacks.

    The model takes them for contents of the dataset unless it is told.
    Across languages the comparison says nothing, so the result is empty.
    """
    # The requested place is a filter, not a word supplied by the publisher.
    fields = [_publisher_fields(dataset)]
    for file in dataset.get("resources", ()):
        if isinstance(file, Preview):
            fields += file.more_columns
    record = literal_text(_normal(json.dumps(fields, ensure_ascii=False)))
    request = _normal(request).casefold()
    if not _HAN.search(record):
        words = re.findall(r"[^\W\d_]{3,}", _HAN.sub(" ", request))
        return [
            word
            for word in words
            if not re.search(rf"(?<![^\W_]){word.rstrip('s')}", record)
        ]
    absent = []
    for run in re.findall(rf"{_HAN.pattern}{{2,}}", request):
        pairs = map("".join, zip(run, run[1:]))
        gaps = "".join(
            pair if literal_text(pair) not in record else " " for pair in pairs
        )
        # Neighbouring pairs share a character: 地籍, 籍圖 is 地籍圖.
        absent += [gap[::2] + gap[-1] for gap in gaps.split()]
    return absent


def _publisher_fields(record: Mapping[str, Any]):
    return {key: value for key, value in record.items() if key != "area"}


def _normal(text: str):
    """Give compatibility characters and hyphens one form."""
    text = unicodedata.normalize("NFKC", text)
    return text.replace("\u2010", "-").replace("\u2011", "-")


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
            draft["contains"], reason, citation = _checked(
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
            return shown[:MAX_SENTENCES], shown is closest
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


def _checked(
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


def _has_lead(text: str, english: bool):
    """Whether a text has a phrase that only the code writes."""
    words = _ENGLISH if english else _CHINESE
    text = _normal(text).casefold()
    return any(
        _normal(words[lead]).strip().casefold() in text for lead in _LEADS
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


_FIELD_NAMES: dict[str, SourceField] = {
    "title": "title",
    "organization": "publisher",
    "coverage": "period",
    "formats": "format",
    "format": "format",
    "name": "filename",
    "columns": "column",
    "excerpt": "excerpt",
}


def _field_name(key: str, record: Mapping[str, Any]) -> SourceField | None:
    if key == "coverage" and record[key].get("source") == "title":
        return "title"
    if (
        key == "name"
        and "description" in record
        and not isinstance(record, Preview)
    ):
        return None
    return _FIELD_NAMES.get(key)


def _fields(record: Mapping[str, Any]) -> Iterator[Evidence]:
    """Keep the model input order, including text that has no card field."""
    resource_id = record.resource_id if isinstance(record, Preview) else None
    for key, item in _publisher_fields(record).items():
        if key == "description":
            yield description_evidence(record, _normal(item))
        elif key == "resources":
            for file in item:
                yield from _fields(file)
        else:
            yield from _values_in_field(
                item, _field_name(key, record), resource_id
            )


def _values_in_field(
    value: object, field: SourceField | None, resource_id: str | None
) -> Iterator[Evidence]:
    if isinstance(value, str):
        yield Evidence(field, _normal(value), resource_id)
    elif isinstance(value, dict):
        yield from _values_in_field(list(value.values()), field, resource_id)
    elif isinstance(value, list):
        for item in value:
            yield from _values_in_field(item, field, resource_id)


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


def _decimal(digits: str):
    """Keep leading zeros in identifiers and all parts of dotted codes."""
    whole, dot, fraction = digits.partition(".")
    if not dot or "." in fraction:
        return digits
    fraction = fraction.rstrip("0")
    return (whole or "0") + (f".{fraction}" if fraction else "")


def _numeral(match: re.Match[str]):
    """Read Chinese numerals and explicit ROC years as in the calendar."""
    value = match[0].removeprefix(match["sign"] or "")
    if (key := word_key(value)) in _NUMBER_WORDS:
        return _NUMBER_WORDS[key]
    try:
        if match["roc"]:
            return str(_gregorian_year(number(match["year"]), "roc"))
        if all(char in _DIGITS for char in value):
            return "".join(str(_DIGITS[char]) for char in value)
        return str(number(value))
    except ValueError:
        return value


def _values(match: re.Match[str]):
    sign = "-" if match["sign"] else ""
    if not (digits := match["digits"]):
        return [sign + _numeral(match)]
    # Only a whole, correctly grouped integer part may lose its commas.
    if _GROUPED.fullmatch(digits):
        digits = digits.replace(",", "")
    first, *rest = digits.split(",")
    return [sign + _decimal(first), *map(_decimal, rest)]


def _numbers(fields: Sequence[Evidence]):
    """Keep each number's units and the field where it was read."""
    found: dict[str, dict[Source, set[str]]] = {}
    # A calendar era or a unit in one field cannot qualify another field.
    for item in fields:
        source = item.source
        for match in _NUMBER.finditer(_normal(item.text).casefold()):
            unit = _UNIT.match(match.string, match.end())
            *others, last = _values(match)
            for value in others:
                found.setdefault(value, {}).setdefault(source, set())
            units = found.setdefault(last, {}).setdefault(source, set())
            if unit:
                units.add(unit[1])
    return found


def _labels(text: str):
    return set(_LATIN.findall(text)) | set(_HAN.findall(text))


def _readings(text: str, years: dict[str, set[str]]):
    """Collect year readings and yield adjacent pairs with distinct labels."""
    text = text.casefold()
    matches = list(_NUMBER.finditer(text))
    for index, (first, second) in enumerate(pairwise(matches)):
        left, right = _values(first), _values(second)
        if len(left) != 1 or len(right) != 1 or _YEAR.fullmatch(right[0]):
            continue
        if _YEAR.fullmatch(left[0]):
            years.setdefault(left[0], set()).add(right[0])
            continue
        if left == right:
            continue
        start = matches[index - 1].end() if index else 0
        end = matches[index + 2].start() if index + 2 < len(matches) else None
        middle = text[first.end() : second.start()]
        before = _labels(text[start : first.start()])
        after = _labels(text[second.end() : end])
        a, b = _pair_labels(before, middle, after)
        if a - b and b - a:
            yield {left[0]: a - b, right[0]: b - a}


def _pair_labels(before: set[str], middle: str, after: set[str]):
    parts = _JOINING.split(middle)
    if len(parts) > 1:
        return before | _labels(parts[0]), after | _labels(parts[-1])
    if before:
        return before, _labels(middle)
    return _labels(middle), after


def _supports_pair(text: str, fields: Sequence[Evidence]):
    """A pair can change order, but its labels must travel with its values."""
    years: dict[str, set[str]] = {}
    claims = list(_readings(text, years))
    if not claims and len(years) < 2:
        return True

    record: dict[str, set[str]] = {}
    pairs: dict[frozenset[str], list[dict[str, set[str]]]] = {}
    for field in fields:
        for pair in _readings(field.text, record):
            pairs.setdefault(frozenset(pair), []).append(pair)
    for a, b in combinations(years.keys() & record.keys(), 2):
        if (
            len(years[a]) == len(years[b]) == 1
            and years[a] != years[b]
            and years[a] == record[b]
            and years[b] == record[a]
        ):
            return False
    return all(_agrees(c, pairs.get(frozenset(c), ())) for c in claims)


def _agrees(claim: dict[str, set[str]], pairs: Sequence[dict[str, set[str]]]):
    a, b = claim
    reversed_pair = False
    for pair in pairs:
        if claim[a] & pair[a] and claim[b] & pair[b]:
            return True
        if claim[a] & pair[b] and claim[b] & pair[a]:
            reversed_pair = True
    return not reversed_pair


def _supports_numbers(
    text: str,
    record: Mapping[str, dict[Source, set[str]]],
    hits: set[Source],
):
    for value, claim in _numbers([Evidence(None, text)]).items():
        sources = record.get(value)
        required = claim[Source(None)]
        if not sources or not required <= set().union(*sources.values()):
            return False
        hits.update(
            source
            for source, units in sources.items()
            if not required or units & required
        )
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
    full = len(shown) == MAX_SENTENCES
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


def sentence(
    dataset: Mapping[str, Any],
    explanation: str | None,
    request: str,
    *,
    english: bool,
    lead: str = "",
    closest: bool = False,
    fits: bool = True,
):
    """Compose one shown sentence.

    :param explanation: the model's words, or None to name the dataset only.
    :param request: what the person wrote. The facts it names come first.
    :param lead: the key of the text that the sentence starts with.
    :param closest: whether to call the dataset the closest match.
    :param fits: False if the closest dataset does not seem to fit. The
        sentence says so about this dataset only, never about the others.
    """
    words = _ENGLISH if english else _CHINESE
    title = _short_title(dataset["title"])
    text = _explanation(explanation or "", title, english)
    start = words["title"].format(title) if title else words["untitled"]
    link, end = words["gap"], words["end"]
    if closest:
        start = words["closest"] + start
        link = words["which"] if fits else words["doubt"] + words["it"]
        end = end if fits or text else words["doubt"]
    start = (words[lead] if lead else "") + start
    start = start[0].upper() + start[1:] + (text and link + text)
    facts = _facts(dataset, request, english)
    # The API limits a sentence. The last facts are the least useful.
    while len(start + _listed(facts, english) + end) > (
        MAX_OVERVIEW_SENTENCE_CHARS
    ):
        facts.pop()
    return start + _listed(facts, english) + end


def _listed(facts: Sequence[str], english: bool):
    if not facts:
        return ""
    return f" ({', '.join(facts)})" if english else f"（{'，'.join(facts)}）"


def _explanation(text: str, title: str, english: bool):
    text = _OPEN_BRACKET.sub("", text).rstrip(" ,，")
    if title and text.casefold().startswith(title.casefold() + " "):
        text = text[len(title) + 1 :]
    if english:
        return text
    text = re.sub(r"(?<=[^\x00-\x7f])\s*,\s*|,\s*(?=[^\x00-\x7f])", "，", text)
    # Leave out a first clause that says the title again after its verb.
    first, _, rest = text.partition("，")
    return rest if rest and len(first) > 5 and first[2:] in title else text


def _short_title(title: str):
    """Return a title that is safe between quotes, or "" for a notice."""
    title = clean_publisher_label(title).translate(_TITLE_QUOTES)
    # Two single quotes look like a double one.
    title = re.sub(r"(['‘’])['‘’]+", r"\1", title)
    title = " ".join(
        "".join(
            char if unicodedata.category(char) not in _HIDDEN else " "
            for char in title
        ).split()
    )
    columns = 0
    for end, char in enumerate(title):
        columns += 2 if unicodedata.east_asian_width(char) in "FW" else 1
        if columns > _TITLE_COLUMNS:
            cut = title[:end]
            if char.isascii() and " " in cut:
                cut = cut[: cut.rindex(" ")]
            return _OPEN_BRACKET.sub("", cut).rstrip() + "…"
    return title


def _facts(dataset: Mapping[str, Any], request: str, english: bool):
    """Catalog facts that help to choose: the recorded period, the years in
    file names when the period lacks them, and the first formats."""
    request = unicodedata.normalize("NFKC", request)
    separator = ", " if english else "、"
    start, end, facts = _recorded_period(dataset["coverage"], english)
    if years := _other_file_years(dataset, start, end, request):
        listed = separator.join(_year_runs(years, english))
        facts.append(
            f"file names say {listed}" if english else f"檔名標示 {listed} 年"
        )
    named = list(map(canonical_format, re.findall(r"[A-Za-z0-9]+", request)))
    # A label can be any text of the publisher. Only known formats are shown.
    known = dict.fromkeys(
        filter(None, map(canonical_format, dataset["formats"]))
    )
    # The formats that the person named come first, in the person's order.
    formats = sorted(known, key=[*named, *known].index)[:MAX_FORMATS]
    return facts + ([separator.join(formats)] if formats else [])


def _year_runs(years: Sequence[str], english: bool):
    """Join more than three years into runs without a gap."""
    if len(years) <= 3:
        return years
    runs: list[list[str]] = []
    for year in years:
        if runs and int(year) == int(runs[-1][-1]) + 1:
            runs[-1].append(year)
        else:
            runs.append([year])
    to = "to" if english else "至"
    return [
        run[0] if len(run) == 1 else f"{run[0]} {to} {run[-1]}" for run in runs
    ]


def _recorded_period(coverage: Mapping[str, Any], english: bool):
    """The period that the card shows, and the words for it."""
    start, end = coverage["start"], coverage["end"]
    if not (start or end) or coverage_status(start, end) == "invalid":
        return None, None, []
    period = _period(start, end, english)
    if coverage.get("source") == "title":
        period = ("title says " if english else "標題標示 ") + period
    return start, end, [period]


def _other_file_years(
    dataset: Mapping[str, Any],
    start: str | None,
    end: str | None,
    request: str,
):
    """All years in file names, or those that the person asked for if they
    lie outside the recorded period."""
    years = list(map(str, dataset["file_years"]))
    if not (start or end):
        return years
    first, last = start or "0", end or "9"
    asked = _YEAR.findall(request)
    return [y for y in years if y in asked and not first[:4] <= y <= last[:4]]


def _open_period(start: str | None, end: str | None, english: bool):
    bound = _moment(_date(start or end or ""), english)
    if english:
        return f"from {bound}" if start else f"until {bound}"
    return f"{bound}起" if start else f"至 {bound}"


def _period(start: str | None, end: str | None, english: bool):
    if not (start and end):
        return _open_period(start, end, english)
    first, last = _date(start), _date(end)
    # Months help for a short period, unless it is one of whole years.
    if (
        (first[1] and last[1])
        and last[0] - first[0] < 2
        and (first[1], last[1]) != (1, 12)
    ):
        return _months(first, last, english)
    if first != last and first[0] == last[0] and None in first + last:
        ends = _moment(first, english), _moment(last, english)
        return (" to " if english else "至 ").join(ends)
    years = "–".join(dict.fromkeys((str(first[0]), str(last[0]))))
    return years if english else f"{years} 年"


def _months(
    first: tuple[int, int | None], last: tuple[int, int | None], english: bool
):
    if first == last:
        return _moment(first, english)
    opening, closing = _moment(first, english), _moment(last, english)
    if english:
        if first[0] == last[0]:
            opening = calendar.month_name[first[1] or 0]
        return f"{opening} to {closing}"
    if first[0] == last[0]:
        closing = f"{last[1]} 月"
    return f"{opening}至 {closing}"


def _date(value: str):
    year, *rest = (int(part) for part in value.split("-"))
    return year, rest[0] if rest else None


def _moment(date: tuple[int, int | None], english: bool):
    year, month = date
    if english:
        return f"{calendar.month_name[month]} {year}" if month else str(year)
    return f"{year} 年 {month} 月" if month else f"{year} 年"
