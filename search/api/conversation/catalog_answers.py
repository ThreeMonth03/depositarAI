"""Resolve catalogue follow-ups against verified public records."""

import re
import unicodedata

from search.api.shared.catalog import sealed_bundle, withdrawals

from . import cues
from .calendar import number
from .contract import NUMBER_WORD

_QUESTION = re.compile(
    r"[?？嗎吗]|想確認|\b(?:is|are|does|do|did|which|what|where|would|can)\b",
    re.I,
)
_REFERENCE = re.compile(
    r"這[個个]圖層|那[筆笔]|裡面|里面|有附|which file|^是.{1,36}(?:還是|还是)"
    r"|\b(?:the|this|that)\s+(?:\w+\s+){0,2}(?:layer|csv|record|file)\b",
    re.I,
)
_PROPERTY = re.compile(
    r"格式|文章|圖層|图层|有附|附件|座標|坐標|坐标|經緯度|涵[蓋盖]|範圍|范围"
    r"|來源|来源|哪[兩两幾几]個地方|(?:整份|完整).{1,30}(?:還是|还是)"
    r"|\b(?:formats?|shapefile|coordinates?|coverage|cover|provenance|"
    r"source|come from|based on|which file|csv|xlsx|pdf)\b",
    re.I,
)
_COMPARE = re.compile(
    r"(?:能|可以)用(?P<zh>[^。？?]+?)(?:替代|取代)這[份筆]"
    r"|\b(?:would|could|can|is)\s+(?:the\s+)?(?P<en>[^?]+?)\s+"
    r"(?:be (?:an? )?(?:equivalent |comparable )?(?:replacement|substitute)"
    r"|(?:replace|comparable to) (?:it|this|that)(?: dataset)?)\b",
    re.I,
)
_NEW_SEARCH = re.compile(
    r"改[成找查為为]|換成|换成|只要|篩選|筛选|\b(?:instead,|find|search|"
    r"show me|only|filter to)\b",
    re.I,
)
_ID = re.compile(
    r"(?<![a-z0-9_-])(?:[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"
    r"|[a-z][a-z0-9_]*-\d[a-z0-9_-]+)(?![a-z0-9_-])",
    re.I,
)
_SELECT = re.compile(
    rf"第\s*({NUMBER_WORD})\s*筆"
    r"|\b(?:result|record)\s*#?([1-9]\d?)\b"
    r"|\b(first|second|third) (?:result|record|dataset)\b",
    re.I,
)
_WORD = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]+", re.I)


def intent(request):
    """Recognize questions about a record, separately from search edits."""
    query = unicodedata.normalize("NFKC", request.query)
    if (
        cues.requests_file_rows(query)
        or cues.resource_version_followup(query)
        or _NEW_SEARCH.search(query)
    ):
        return False
    if request.previous_dataset_ids and _COMPARE.search(query):
        return True
    return bool(
        (
            request.pending
            or request.previous_dataset_ids
            or _ID.search(request.state.topic)
            or _ID.search(query)
        )
        and _QUESTION.search(query)
        and _PROPERTY.search(query)
        and (
            _REFERENCE.search(query)
            or _SELECT.search(query)
            or _ID.search(query)
            or cues.refers_to_known_item(query)
        )
    )


def _key(text):
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return "".join(_WORD.findall(normalized.replace("台", "臺")))


def _named(documents, text):
    key = _key(text)
    ids = set(_ID.findall(text.lower()))
    return [
        row
        for row in documents
        if row["dataset_id"] in ids
        or row["name"] in ids
        or (
            len(title := _key(row["title"])) >= 4
            and (title in key or title.removesuffix("資料") == key)
        )
    ]


def _pending_record(documents, pending):
    # Require one title containing several literal words from the pending
    # query, including a pair in the same order. Ties need an identifier.
    words = _WORD.findall(pending.lower())
    pairs = set(zip(words, words[1:]))
    candidates = []
    for row in documents:
        title = _WORD.findall(row["title"].lower())
        if not pairs.intersection(zip(title, title[1:])):
            continue
        overlap = len(set(title).intersection(words))
        if overlap >= 4:
            candidates.append((overlap, row))
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    if candidates and (
        len(candidates) == 1 or candidates[0][0] > candidates[1][0]
    ):
        return candidates[0][1]
    return None


def _primary(request, documents, by_id):
    explicit = _named(documents, request.query)
    if explicit or _ID.search(request.query):
        return explicit[0] if len(explicit) == 1 else None
    topic = request.state.topic
    if topic and _ID.search(topic):
        matches = _named(documents, topic)
        if len(matches) == 1:
            return matches[0]
    if request.previous_dataset_ids:
        match = _SELECT.search(request.query)
        rank = _position(match) if match else 1
        if 1 <= rank <= len(request.previous_dataset_ids):
            return by_id.get(request.previous_dataset_ids[rank - 1])
        return None
    if request.pending:
        return _pending_record(documents, request.pending)
    return None


def _position(match):
    if match[3]:
        return ("first", "second", "third").index(match[3].lower()) + 1
    return number(match[1] or match[2])


def _resource_terms(query):
    if re.search(r"座標|坐標|坐标|經緯度|coordinates?", query, re.I):
        return {"coordinates", "latitude", "longitude", "坐標", "經緯度"}
    if re.search(r"\b(?:together|merged|combined)\b|合併|合并", query, re.I):
        return {"union", "combined", "merged", "合併", "合并"}
    return set(_WORD.findall(query.lower()))


def _record_text(row, conditions, query):
    title = row["title"][:250]
    description = row["notes"][:800].strip()
    formats = "、".join(row["resource_formats"][:16])
    resources = conditions["resource_names"]
    terms = _resource_terms(query)
    ordered = sorted(
        resources,
        key=lambda entry: len(
            terms.intersection(_WORD.findall(" ".join(entry).lower()))
        ),
        reverse=True,
    )
    listed = "、".join(
        f"{name[:120]} ({fmt[:20]})" if fmt else name[:120]
        for name, fmt in ordered[:5]
        if name
    )
    return "\n".join(
        line
        for line in (
            f"《{title}》 — {row['organization_title'][:90]}",
            f"目錄格式：{formats}。" if formats else "目錄未標示檔案格式。",
            f"目錄資源：{listed}。" if listed else "",
            f"目錄描述：{description}" if description else "",
        )
        if line
    )


def catalog_records(settings):
    bundle = sealed_bundle(settings)
    excluded = withdrawals(settings).ids
    documents = {
        row["dataset_id"]: row
        for row in bundle.documents
        if row["dataset_id"] not in excluded
    }
    return documents, bundle.condition_metadata


async def answer(request, documents, metadata, translate):
    compare = _COMPARE.search(request.query)
    primary_request = (
        request.model_copy(update={"query": ""}) if compare else request
    )
    first = _primary(primary_request, documents.values(), documents)
    if first is None:
        return None
    text = _record_text(first, metadata[first["dataset_id"]], request.query)
    if compare is None:
        return text
    subject = compare["zh"] or compare["en"]
    matches = _named(documents.values(), subject)
    if not matches:
        for translation in await translate(subject):
            matches.extend(_named(documents.values(), translation))
    if len(matches) != 1 or matches[0] == first:
        return None
    second = matches[0]
    other = _record_text(second, metadata[second["dataset_id"]], subject)
    return f"目錄資訊不足以確認可互相替代。\n\n{text}\n\n{other}"
