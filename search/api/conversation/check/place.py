"""Check place and distance against the selected wording and prior place."""

import re
from dataclasses import replace

from search.catalog.query import MAX_QUERY_CHARS
from search.planning.conditions import is_area_preference

from .. import cues, extract, places
from ..commit import ChoiceTurn, carried_time, replace_plan_topic
from ..extract import read_planning_value as _read_value
from ..file_edits import FormatConflict
from ..file_grounding import file_format_filter, literal_format_patch
from ..planner_models import TurnPlan
from ..wire_types import TurnRequest
from . import evidence as decision_evidence
from . import topic as topic_check


def record_anchor_patch(plan, planning_request):
    place = plan.decisions.place
    if place and place.reference == "record":
        return {
            "place_evidence": decision_evidence.record_place_evidence(
                place, planning_request
            )
        }
    return {}


def keep_nearby_refinement(
    plan, request, raw, clauses: extract.ClauseEvidence
):
    """A bare place change has no new time or file conditions."""
    if (
        isinstance(plan, TurnPlan)
        and request.state.topic
        and not request.pending
        and request.query != raw.query
        and clauses.place_replacement
    ):
        plan = plan.model_copy(
            update={
                "action": "refine",
                "formats": "keep",
                "extensions": "keep",
            }
        )
        return carried_time(plan, request.state)
    return plan


def preserve_search_subject(request, plan, text: extract.TextEvidence):
    if isinstance(request, ChoiceTurn) or request.pending:
        return plan
    previous = request.state.topic
    topic = plan.topic
    if previous and (update := _read_value(text.area_update)):
        topic = _updated_area_subject(request, topic, update)
        plan = plan.model_copy(update={"action": "refine"})
    elif previous and (plan.time_op == "set" or plan.formats != "keep"):
        if updated := _read_value(text.updated_object):
            topic = updated
            plan = plan.model_copy(update={"action": "refine"})
    current = topic or previous
    if current:
        missing = [
            era
            for era in _read_value(text.clauses).historic_eras
            if era.casefold() not in current.casefold()
        ]
        if missing:
            topic = " ".join((current, *missing))
    if topic != plan.topic and topic and len(topic) <= MAX_QUERY_CHARS:
        return replace_plan_topic(plan, topic)
    return plan


def _updated_area_subject(request, topic, update):
    previous = request.state.topic
    if update[0].isascii():
        return ranking_subject(previous, request.state.place) or previous
    return places.area_update_topic(request.query, previous, topic, update)


def without_exclusions(topic, found: cues.Cues):
    return cues.without_places(topic, found.places)


def distance_omitted(
    request, text: extract.TextEvidence | None, pending_query
):
    distance = (
        _read_value(text.distance)
        if text is not None and text.original_query == request.query
        else places.distance_evidence(request.query)
    )
    if distance:
        return True
    if not isinstance(request, TurnRequest) or not request.pending:
        return False
    return places.distance_evidence(pending_query(request))


def commit_place(request, plan, base, candidate, supported):
    place = candidate.place, candidate.place_anchor, candidate.place_source
    source = "map" if base.has_map_area else base.place_source
    previous = base.place, base.place_anchor, source
    if place == previous or _derived_anchor(place, previous):
        return previous, []
    if _literal_area_change(request, candidate, supported):
        return place, []
    decision = plan.decisions.place if plan.decisions else None
    if (
        request.map_area
        or plan.place_evidence
        or (decision and decision.operation in {"set", "relax"})
    ):
        return place, []
    value = place[1].key if place[0] == previous[0] and place[1] else place[0]
    if value:
        return previous, [area_omission_label(value)]
    return previous, [] if cues.keeps_switch_area(request.query) else ["地區"]


def _literal_area_change(request, candidate, supported):
    if state_area_edit(request):
        return True
    if candidate.browse and (
        candidate.place in places._standalone_areas(request.query)
        or candidate.place == initial_browse_area(request)
    ):
        return True
    return supported and (
        places._turn_area(request)[0]
        or places._listed_areas(request.query)
        or cues.place_replacement_target(request.query)
        or places.relative_location(request.query)
    )


def _derived_anchor(place, previous):
    area, anchor, source = place
    return (
        area == previous[0]
        and anchor is not None
        and anchor.source == "committed_area"
        and anchor.key == area
        and previous[1] is None
        and source == previous[2]
    )


def area_omission_label(key):
    kind, _, value = key.partition(":")
    if kind in {"county", "prefer", "near"}:
        return places.area_label(f"county:{value}")
    if kind == "region":
        return value
    return "地區"


_AREA_CLEAR = re.compile(
    r"不限地[區区]|(?:清除|取消)地[區区](?:篩選|筛选)?|"
    r"any (?:area|region)|(?:clear|remove) (?:the )?(?:area|region) filter",
    re.I,
)
_AREA_ONLY = re.compile(
    r"^(?:只看|只查|[僅仅]限|only\b|(?:focus on|narrow to)\s+)\s*", re.I
)
_AREA_CHANGE = re.compile(r"^change (?:it )?to\s+", re.I)


def _area_edit(query):
    """Read a whole area change, including an explicit clear."""
    text = query.strip(" .!?。！？")
    if _AREA_CLEAR.fullmatch(text):
        return "clear", None
    target = _AREA_ONLY.sub("", text)
    if update := places.area_update(target, whole=True):
        return "set", update[1].replace("prefer:", "county:", 1)
    target = cues.switch_operand(target) or target
    if change := places._AREA_UPDATE.fullmatch(target):
        target = change["place"]
    target = _AREA_CHANGE.sub("", target)
    target = re.sub(r"的(?:[資资]料集?|[數数][據据]集?)$", "", target)
    target = re.sub(r"\s+instead$", "", target, flags=re.I)
    if area := places.filter_operand(target):
        return "set", area
    if places.ambiguous_area_operand(target):
        return "ambiguous", target
    return None


def _area_clauses(query):
    clauses = tuple(extract.query_clauses(query))
    if len(clauses) == 2 and file_format_filter(clauses[1]):
        return clauses
    return query, ""


def state_area_edit(request):
    if (
        not isinstance(request, TurnRequest)
        or isinstance(request, ChoiceTurn)
        or request.pending
        or not request.state.has_search
    ):
        return None
    area, _ = _area_clauses(request.query)
    edit = _area_edit(area)
    if edit and (request.state.browse or edit[0] == "clear"):
        return edit
    return None


def area_refinement():
    return TurnPlan(
        action="refine",
        topic=None,
        time_op="keep",
        time=None,
        formats="keep",
        reason="none",
    )


def area_edit_plan(request):
    plan = area_refinement()
    _, formats = _area_clauses(request.query)
    try:
        edit = (
            literal_format_patch(formats, request.state) if formats else None
        )
    except FormatConflict:
        return plan
    return plan.model_copy(update={"formats": edit}) if edit else plan


def checked_area(
    plan,
    request,
    state,
    response,
    supports_place,
    *,
    keeps_condition,
    clears_all,
    unavailable,
):
    """Select the existing area policy after the other filters apply."""
    if edit := state_area_edit(request):
        return _apply_area_edit(
            edit,
            request,
            state,
            response,
            supports_place,
            clears_all,
            unavailable,
        )
    listed = (
        places.listed_place(request, state, supports_place)
        if isinstance(request, TurnRequest) and not request.map_area
        else None
    )
    if listed is not None:
        area_state = listed
    elif (
        state.browse
        and isinstance(request, TurnRequest)
        and not request.map_area
        and (area := initial_browse_area(request))
    ):
        return _commit_browse_area(state, area, request.query, supports_place)
    elif plan.decisions and plan.decisions.place and not request.map_area:
        area_state = places.decided_place(
            plan,
            request,
            state,
            supports_place,
            keeps_condition=keeps_condition,
        )
    else:
        area_state = places.legacy_place(
            request,
            state,
            response,
            supports_place,
            clears_all=clears_all,
            unavailable=unavailable,
        )
    return area_state


def _apply_area_edit(
    edit, request, state, response, supports_place, clears_all, unavailable
):
    area = places.manual_area(request, clears_all)
    if area and not supports_place:
        return response("unavailable", unavailable)
    if area:
        return state.with_place(area, source="map"), None
    if edit[0] == "ambiguous":
        return state, edit[1]
    key = edit[1]
    if key is None or supports_place:
        return state.with_place(key), None
    return state, area_omission_label(key)


def _commit_browse_area(state, area, query, supported):
    if supported:
        return state.with_place(area), None
    return without_browse_area(state, query), area_omission_label(area)


def without_browse_area(state, query):
    if state.formats or state.extensions or state.time:
        return state.with_place(None)
    return places.with_keyword(state, places.without_distance(query).strip())


def initial_browse_area(request):
    if request.state.has_search or request.pending:
        return None
    mentioned = places.stated_places(request.query)
    area = _literal_place_key(request, mentioned) if mentioned else None
    # A subjectless catalog browse has no relevance ranking to prefer an area.
    if area is not None and is_area_preference(area):
        return area.replace("prefer:", "county:", 1)
    return area


_ANCHOR_WORDING = re.compile(
    r"為(?:起點|基準|中心|參考)|[參参]考[點点]|起[點点]|"
    r"\b(?:anchor|reference point|starting point|start(?:ing)? from)\b",
    re.I,
)


def _covers_place(key, options):
    if not key or not options:
        return False
    kind, _, value = key.partition(":")
    if kind in {"county", "near", "prefer"}:
        if f"county:{value}" in options:
            return True
    return key in options


def without_applied_area(topic, area, titles=()):
    """Remove area filters from the topic and keep ranking preferences."""
    if not topic or not area or is_area_preference(area):
        return topic
    stripped = topic_check.strip_stated_places(
        topic,
        covers=lambda keys: _covers_place(area, keys),
        titles=titles,
        keep=_names_feature,
    )
    if stripped == topic:
        return topic
    return " ".join(stripped.strip(" ,，、").split()) or topic


# A place prefix can begin a feature's name rather than stand for its
# administrative area. Longer or differently worded names use catalog
# and quoted-title evidence. 溪流, 河川 and 山區 are generic words, but
# 溪流域 is one river's basin.
_FEATURE_SUFFIX = re.compile(
    r"河(?!川)|溪(?!流(?!域))|山(?![區区])|公[園园]|[車车測测]?站|"
    r"港|盆地|[縱纵]谷|(?:立)?[動动]物[園园]|捷[運运](?:路[網网])?|"
    r"(?:[監监][測测]|[觀观][測测])[網网]"
    r"|\s+(?:River|Creek|Mountain|Park|Station|Network)\b"
)
# A county can also qualify a named feature, as in <County><Name>溪 or
# "<County> <Name> River". A Chinese name part has two or three
# characters without a feature word. A generic word such as 野溪, 登山,
# 高山, 淺山, 運河, 山區河流 or 溪流河口 names a kind of place, not one.
_QUALIFIED_FEATURE = re.compile(
    r"(?:(?![的之與与和及或在河溪山])[\u3400-\u9fff]){2,3}?"
    r"(?<![野登爬高深淺浅運运火冰江大小上下])"
    r"(?:河(?!川)|溪(?!流(?!域))|山(?![區区]))"
    r"|\s+(?:[A-Z][a-z]+\s+){1,2}"
    r"(?:River|Creek|Mountain|Park|Station|Network)\b"
)
_DIRECT_ENGLISH_FEATURE = re.compile(
    r"\s+(?:harbou?r|basin|zoo|river|creek|metro(?: network)?|mrt)\b", re.I
)
_ADMINISTRATIVE_NAME = re.compile(
    r"[市縣县鄉乡鎮镇區区]$|\s+(?:city|county|district|township)$", re.I
)
# After a full administrative name these begin generic words, as in
# <County>山崩 or <County>河道, not a feature named after the place.
_GENERIC_START = re.compile(r"山[崩坡洪]|河[濱滨道岸床堤]")
_FORMOSAN = re.compile(r"\bFormosan\b", re.I)
_RANKING_LOCATION_PREFIX = re.compile(
    r"(?:\b(?:in|within|near|around|across|throughout|from|of)\s+"
    r"(?:the\s+)?|位[於于]|[來来]自|[在於于從从])\s*$",
    re.I,
)
_RANKING_LOCATION_SUFFIX = re.compile(
    r"(?:['’]s\b|\s*(?:附近|一[帶带])?\s*的|附近|一[帶带])"
)
_WORD_EDGE = r"(?<![\w-]){}(?![\w-])"
_TAIWAN_NAME = re.compile(r"[臺台][灣湾]|\bTaiwan\b", re.I)


def state_query(state, *, topic=None):
    """Render a committed subject and any unresolved literal calendar text."""
    topic = state.topic if topic is None else topic
    if state.unapplied_time:
        suffix = " " + state.unapplied_time.text
        return topic[: MAX_QUERY_CHARS - len(suffix)].rstrip() + suffix
    return topic


def ranking_subject(
    topic,
    area,
    titles=(),
    *,
    source_subject=None,
    qualifiers_only=False,
    stale=False,
):
    """Remove the committed area from rank text outside subject names.

    :param stale: whether the area was replaced or removed. Its words also
        leave a named feature they qualify, but never one they begin.
    """
    if not topic or not area:
        return topic
    masked = cues._without_quoted_text(topic)
    for title in titles:
        masked = re.sub(
            re.escape(title), lambda m: " " * len(m[0]), masked, flags=re.I
        )
    masked = places._unexcluded_place_text(masked)
    names = {
        name
        for name, keys in places.stated_places(masked).items()
        if _covers_place(area, keys)
    }
    if (
        source_subject is not None
        and area.startswith("region:")
        and not (
            _TAIWAN_NAME.search(source_subject)
            or _FORMOSAN.search(source_subject)
        )
    ):
        # A translated regional qualifier can lose its direction. Preserve
        # the country name when it belongs to the source subject itself.
        names.update(match[0] for match in _TAIWAN_NAME.finditer(masked))
    spans = tuple(
        _ranking_place_spans(
            masked, names, qualifiers_only=qualifiers_only, stale=stale
        )
    )
    if not spans:
        return topic
    parts, previous = [], 0
    for start, end in spans:
        parts.append(topic[previous:start])
        previous = end
    parts.append(topic[previous:])
    return " ".join(" ".join(parts).split()).strip(" ,，、;；")


def _names_feature(text, span, *, stale=False):
    start, end = span
    administrative = _ADMINISTRATIVE_NAME.search(text, start, end)
    if administrative and _GENERIC_START.match(text, end):
        return False
    return bool(
        _FEATURE_SUFFIX.match(text, end)
        or (not stale and _QUALIFIED_FEATURE.match(text, end))
        or (not administrative and _DIRECT_ENGLISH_FEATURE.match(text, end))
    )


def _ranking_place_spans(text, names, *, qualifiers_only, stale=False):
    spellings = [
        _WORD_EDGE.format(re.escape(name))
        if name.isascii()
        else re.escape(name)
        for name in sorted(names, key=len, reverse=True)
    ]
    if not spellings:
        return
    for match in re.finditer("|".join(spellings), text, re.I):
        start, end = match.span()
        if _names_feature(text, match.span(), stale=stale):
            continue
        prefix = _RANKING_LOCATION_PREFIX.search(text, 0, start)
        suffix = _RANKING_LOCATION_SUFFIX.match(text, end)
        if qualifiers_only and not (
            prefix
            or suffix
            or text[:start].rstrip().endswith((",", "，", "、"))
        ):
            continue
        yield (
            prefix.start() if prefix else start,
            suffix.end() if suffix else end,
        )


def clean_committed_topic(committed, state, query):
    titles = topic_check.quoted_titles(query)
    topic = without_applied_area(state.topic, state.place, titles)
    retrieval_topic = state.topic
    state = state.model_copy(update={"topic": topic})
    plan = committed.plan.model_copy(
        update={
            "topic": topic if committed.plan.topic else None,
        }
    )
    return replace(
        committed, state=state, plan=plan, retrieval_topic=retrieval_topic
    )


def _literal_place_key(request, mentioned):
    key, omitted, choices = places._turn_area(request)
    if key and all(
        _covers_place(key, options) for options in mentioned.values()
    ):
        return key
    if omitted or choices or len(mentioned) != 1:
        return None
    ((_, options),) = mentioned.items()
    if len(options) != 1:
        return None
    return options[0].replace("county:", "prefer:", 1)


def reconcile_place(request, plan, state, supported):
    """Keep a verified area or recover a single safe literal area."""
    mentioned = places.stated_places(request.query)
    if not mentioned:
        return state, []
    anchor = state.place_anchor
    anchor_key = (
        anchor.key
        if anchor and _ANCHOR_WORDING.search(request.query)
        else None
    )
    missing = {
        name: options
        for name, options in mentioned.items()
        if not _covers_place(state.place, options)
        and not _covers_place(anchor_key, options)
    }
    missing = _unlisted_mentions(request.query, state.place, missing)
    decision = getattr(plan.decisions, "place", None)
    if (
        missing
        and supported
        and not request.map_area
        and not anchor_key
        and not request.pending
        and not (decision and decision.reference == "unresolved")
        and (
            not state.place
            or decision
            and decision.operation in {"keep", "clear"}
        )
        and (key := _literal_place_key(request, mentioned))
    ):
        # A broad region has no supported preference mode.
        state = state.with_place(key)
        missing = {
            name: options
            for name, options in missing.items()
            if not _covers_place(key, options)
        }
    return state, list(missing)


def _unlisted_mentions(query, area, missing):
    listed = places._listed_areas(query)
    if area and listed and places._exact_list_area(listed) == area:
        return {
            name: options
            for name, options in missing.items()
            if name not in listed
        }
    return missing
