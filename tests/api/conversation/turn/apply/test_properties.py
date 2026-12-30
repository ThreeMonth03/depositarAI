"""Check generated plans against the state, notices and wire format."""

import json
import re
from dataclasses import replace

from hypothesis import example, given, settings
from hypothesis import strategies as st

from depositarai.api.conversation import changes
from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.ask import reply_schema
from depositarai.api.conversation.turn.limits import LIMIT_ROLES
from depositarai.api.conversation.turn.mention_parts import (
    MAX_MENTIONS,
    Mention,
    numbered,
)
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.period_mentions import committed_year
from depositarai.api.conversation.turn.reply import Reading, read_reply
from depositarai.api.conversation.turn.roles import (
    KINDS,
    ROLES,
    SEARCH_KINDS,
    allowed_roles,
    says_to_keep,
)
from depositarai.api.conversation.wire.types import SearchState
from depositarai.catalog.choices import CATALOG_FIELDS
from depositarai.conditions.predicates import date_bounds
from tests.api.conversation.fixtures.applied import HUALIEN, YILAN, run
from tests.api.conversation.fixtures.mentions import CLOCK
from tests.support.dataset_fixtures import with_usual

# A county and a city have this name.
CHIAYI = ("county:10010", "county:10020")

TIMES = (
    ("1999年", ("1999", "1999")),
    ("2004到2009年", ("2004", "2009")),
    ("2009年", ("2009", "2009")),
    ("民國98年", ("2009", "2009")),
    ("2012-05", ("2012-05", "2012-05")),
    ("去年", ("2024", "2024")),
    ("近幾年", ()),
)
FILES = (
    ("SPSS", ()),
    ("KML", ("KML",)),
    ("KML 檔", ("KML",)),
    ("CSV", ("CSV",)),
    ("PDF", ("PDF",)),
)
SUFFIXES = ((".gpx", ("gpx",)), (".kmz", ("kmz",)), (".tar.gz", ("tar.gz",)))
PLACES = (
    ("宜蘭", (f"county:{YILAN}",)),
    ("Yilan", (f"county:{YILAN}",)),
    ("Hualien", (f"county:{HUALIEN}",)),
    ("嘉義", CHIAYI),
    ("南部", ("region:南部",)),
    ("韓國", ()),
)
CUES = {
    "time": (
        *("", "from", "until", "unclear_bound", "whole", "exclude", "remove"),
    ),
    "formats": ("", "exclude", "remove", "together"),
    "extensions": ("", "exclude", "remove", "together"),
    "place": ("", "exclude", "only"),
    "language": ("",),
    "licence": ("",),
    "file_access": ("",),
}
OTHERS = {
    "time": (
        Mention("time", "不限時間", cue="any"),
        Mention("time", "年份照舊", cue="keep"),
        Mention("time", "農曆三月初三", cue="lunar"),
        Mention("time", "2006年", ("2006", "2006"), "topic"),
    ),
    "formats": (
        Mention("formats", "any format", cue="any"),
        Mention("formats", "格式不變", cue="keep"),
    ),
    "extensions": (Mention("extensions", "不限副檔名", cue="any"),),
    "place": (
        Mention("place", "不限地區", cue="any"),
        Mention("place", "同樣地區", cue="keep"),
        Mention("place", "附近", cue="nearby"),
    ),
    "all": (
        Mention("all", "取消所有條件", cue="any"),
        Mention("all", "其他不變", cue="keep"),
    ),
    "language": (
        Mention("language", "日文資料"),
        Mention("language", "不限語言", cue="any"),
    ),
    "licence": (
        Mention("licence", "CC BY-NC"),
        Mention("licence", "any license", cue="any"),
        Mention("licence", "授權不變", cue="keep"),
    ),
    "file_access": (Mention("file_access", "不限取得方式", cue="any"),),
    "publisher": (Mention("publisher", "不限發布者", cue="any"),),
    "data_type": (
        Mention("data_type", "any data type", cue="any"),
        Mention("data_type", "資料類型不變", cue="keep"),
    ),
    "other": (
        Mention("other", "最新", cue="latest"),
        Mention("other", "環保署發布"),
    ),
}
VALUES = {
    "time": TIMES,
    "formats": FILES,
    "extensions": SUFFIXES,
    "place": PLACES,
    "language": (("英文資料", ("eng",)), ("中文的資料", ("zho",))),
    "licence": (
        ("可以商用", ("open",)),
        ("CC BY", ("cc-by",)),
        ("非商業使用", ("open", "cc-by-nc-sa")),
    ),
    "file_access": (("可以下載", ("available",)),),
}


def field_mentions(field):
    if field not in VALUES:
        return st.sampled_from(OTHERS[field])
    valued = st.builds(
        lambda pair, cue: Mention(
            field, *pair, cue if pair[1] or cue != "together" else ""
        ),
        st.sampled_from(VALUES[field]),
        st.sampled_from(CUES[field]),
    )
    return st.one_of(valued, valued, st.sampled_from(OTHERS[field]))


# Few fields in one turn, so that their edits often meet.
MENTIONS = (
    st.lists(st.sampled_from(sorted(OTHERS)), min_size=1, unique=True)
    .flatmap(
        lambda fields: st.lists(
            st.one_of(*map(field_mentions, fields)),
            min_size=1,
            max_size=5,
            unique_by=lambda mention: mention.text,
        )
    )
    .map(tuple)
)


def groups(values):
    return st.none() | st.builds(
        lambda members, split, mode: {
            "mode": mode,
            "include": members[:split],
            "exclude": members[split:],
        },
        st.lists(st.sampled_from(values), min_size=1, max_size=3, unique=True),
        st.integers(min_value=0, max_value=3),
        st.sampled_from(("any", "all")),
    )


STATES = st.builds(
    # Without a topic, the program turns a preferred area into a filter.
    lambda topic, time, lunar, formats, extensions, place, chosen: (
        SearchState.model_validate(
            {
                "topic": topic or "",
                "browse": topic is None,
                "time": time,
                "unapplied_time": lunar if time is None else None,
                "formats": formats,
                "extensions": extensions,
                "place": place
                if topic
                else place and place.replace("prefer:", "county:"),
                **chosen,
            }
        )
    ),
    st.sampled_from(("朱鷺", "ibis 1999年", None)),
    st.sampled_from(
        (
            None,
            {"start": "2004", "end": "2009"},
            {"start": "2009", "end": None},
            {"start": None, "end": "1999"},
        )
    ),
    st.sampled_from((None, {"calendar": "lunar", "text": "農曆正月"})),
    groups(("KML", "CSV", "PDF", "JSON")),
    groups(("gpx", "kmz", "zip")),
    st.sampled_from(
        (None, f"prefer:{YILAN}", f"county:{HUALIEN}", "region:南部")
    ),
    st.sampled_from(
        (
            {},
            {"publisher": {"include": ["北岸台"]}},
            {
                "data_type": {"exclude": ["image"]},
                "language": {"include": ["eng"]},
            },
            {"licence": {"include": ["open"], "exclude": ["cc-by-sa"]}},
        )
    ),
) | st.just(SearchState())
ANY_ROLE = st.sampled_from(
    sorted({r for role in ROLES.values() for r in role})
)

EXAMPLES = settings(max_examples=400)


@st.composite
def turns(draw):
    mentions, state = draw(MENTIONS), draw(STATES)
    if draw(st.booleans()):
        # Otherwise all of them stand in one list.
        mentions = tuple(
            replace(item, run=number) for number, item in enumerate(mentions)
        )
    roles = {}
    for number, mention in enumerate(mentions, 1):
        roles_offered = allowed_roles(mention, state)
        offered = st.sampled_from(roles_offered)
        # The plain role is include, or remove for a waiver.
        plain = st.just(
            "include" if "include" in roles_offered else roles_offered[-1]
        )
        # Mostly answers the schema permits, and sometimes any other.
        role = draw(
            st.one_of(offered, plain, plain, offered, ANY_ROLE, st.none())
        )
        if role is not None:
            roles[str(number)] = role
    words = ["朱鷺", "ibis", "的", "和", *(m.text for m in mentions)]
    topic = draw(
        st.none()
        | st.lists(st.sampled_from(words), max_size=5).map(" ".join)
        | st.lists(st.sampled_from(words), max_size=5).map("的".join)
    )
    searches = st.sampled_from(sorted(SEARCH_KINDS))
    kind = draw(st.one_of(searches, searches, st.sampled_from(KINDS)))
    return state, mentions, roles, topic, kind


def ends_match(state, mention, sides):
    ends = state.time.start, state.time.end
    return all(
        ends[side] is not None
        and date_bounds(ends[side])[side]
        == date_bounds(mention.values[side])[side]
        for side in sides
    )


def limit_lifted(state, mention, others):
    """Only what the other placed mentions set or keep may remain."""
    everything = {"time", "formats", "extensions", "place", *CATALOG_FIELDS}
    fields = everything if mention.field == "all" else {mention.field}
    fields = fields - {other.field for other in others}
    left = [getattr(state, field) for field in fields]
    if "time" in fields:
        left.append(state.unapplied_time)
    return not any(left)


def check_lift(applied, slots, roles, number):
    """A lifted limit is gone, and no earlier value contradicts it."""
    edits = {
        n: m
        for n, m in slots.items()
        if applied.placed[n] == "state" and m.cue != "any"
    }
    lifted = slots[number]
    assert limit_lifted(applied.state, lifted, edits.values())
    assert not any(
        mention.field == lifted.field
        and role_of(n, slots, roles) not in {"remove", "exclude"}
        and int(n) < int(number)
        for n, mention in edits.items()
    )


# A place that no filter holds also ends the area in force.
EDITS = {"state", "text", "ended"}


def check_kept(applied, slots, number, before):
    """A kept limit stays as it was, unless another mention edits it."""
    edited = {
        mention.field
        for n, mention in slots.items()
        if applied.placed[n] in EDITS and mention.cue != "keep"
    }
    field = slots[number].field
    fields = {"time", "formats", "extensions", "place", *CATALOG_FIELDS}
    for name in (fields if field == "all" else {field}) - edited:
        assert held(applied.state, name) == held(before, name)


def held(state, name):
    """Read a condition; a list may only name the area it preferred."""
    value = getattr(state, name)
    if name == "place" and value:
        return value.replace("prefer:", "county:")
    return value


def separate_ends(slots, roles, placed):
    """Whether two dates without a cue are the ends, in either order."""
    ends = [
        roles.get(number)
        for number, mention in slots.items()
        if placed[number] == "state"
        and mention.field == "time"
        and roles.get(number) in {"from", "until"}
    ]
    return sorted(ends) == ["from", "until"]


def role_of(number, slots, roles):
    """Without a role, a name has the one role of its area's other names."""
    mention, role = slots[number], roles.get(number, "unsure")
    if role != "unsure" or mention.field != "place" or len(mention.values) > 1:
        return role
    others = {
        roles.get(other, "unsure")
        for other, item in slots.items()
        if item.values and item.values == mention.values
    } - {"unsure"}
    return others.pop() if len(others) == 1 else role


def check_committed(applied, slots, roles, number, before):
    """The state holds what this mention and its role ask for."""
    # The wording alone keeps a limit, without a role.
    mention, role = slots[number], role_of(number, slots, roles)
    if mention.cue == "any":
        check_lift(applied, slots, roles, number)
        return
    if mention.cue == "keep":
        check_kept(applied, slots, number, before)
        return
    if mention.cue == "nearby":
        kind, _, area = applied.state.place.partition(":")
        assert kind == "near" and area == before.place.partition(":")[2]
        return
    if separate_ends(slots, roles, applied.placed):
        role = {"from": "end", "until": "end"}.get(role, role)
    assert fulfilled(applied.state, mention, role)


def fulfilled(state, mention, role):
    """Read the committed state without the code under test."""
    condition = getattr(state, mention.field)
    if mention.cue == "lunar":
        return condition is None and state.unapplied_time.text == mention.text
    check = {"time": time_fulfilled, "place": place_fulfilled}
    return check.get(mention.field, file_fulfilled)(state, mention, role)


def time_fulfilled(state, mention, role):
    if role in {"remove", "exclude"}:
        return state.time is None or not ends_match(state, mention, (0, 1))
    if role == "end":
        return any(ends_match(state, mention, (side,)) for side in (0, 1))
    side = {"from": (0,), "until": (1,)}
    if sides := side.get(role) or side.get(mention.cue):
        return ends_match(state, mention, sides)
    first, last = mention.values
    return (state.time.start is None or state.time.start <= first) and (
        state.time.end is None or last <= state.time.end
    )


def place_fulfilled(state, mention, role):
    area = (state.place or "").partition(":")[2]
    keys = [key.partition(":")[2] for key in mention.values]
    ends = role in {"remove", "exclude"}
    return area not in keys if ends else [area] == keys


def file_fulfilled(state, mention, role):
    group = getattr(state, mention.field)
    include = set(group.include) if group else set()
    exclude = set(group.exclude) if group else set()
    values = set(mention.values)
    if role == "remove":
        return not values & (include | exclude)
    if role == "exclude":
        return values <= exclude
    # One value alone is stored as "any".
    joined = mention.cue != "together" or len(include) == 1
    return values <= include and (joined or group.mode == "all")


def runs_on(mention, topic):
    """Whether the phrase begins a longer name in the planner's topic."""
    gap = " ?" if mention.text.isascii() else ""
    name = re.escape(mention.text) + gap + r"(?!的)\w"
    return mention.field != "time" and bool(re.search(name, topic))


def check_place(place, mention, state):
    if place == "order":
        assert mention.cue == "latest"
        assert not (state.time or state.unapplied_time)
    if place in {"topic", "text"}:
        assert mention.text in state.topic
    if place == "text":
        assert state.place is None
    if place == "ended":
        assert getattr(state, mention.field) is None or (
            mention.field == "place" and state.place.startswith("prefer:")
        )


@example(
    (
        SearchState(),
        (Mention("time", "2015到2020年", ("2015", "2020")),),
        {"1": "topic"},
        "八掌溪淤沙2015到2020年",
        "new_search",
    )
)
@example(
    (
        SearchState(),
        (
            Mention("extensions", "不限副檔名", cue="any"),
            Mention("time", "1999年", ("1999", "1999"), "from"),
        ),
        {"1": "remove", "2": "from"},
        None,
        "new_search",
    )
)
@example(
    (
        SearchState(),
        (Mention("time", "1999年", ("1999", "1999"), "until"),),
        {"1": "until"},
        "朱鷺",
        "new_search",
    )
)
@example(
    (
        SearchState(),
        (
            Mention("place", "宜蘭", (f"county:{YILAN}",)),
            Mention("place", "嘉義", CHIAYI),
            Mention("place", "同樣地區", cue="keep"),
        ),
        {"1": "include", "2": "include", "3": "unsure"},
        "朱鷺",
        "new_search",
    )
)
@example(
    (
        SearchState(),
        (
            Mention("all", "取消所有條件", cue="any"),
            Mention("place", "不限地區", cue="any"),
            Mention("place", "嘉義", CHIAYI),
        ),
        {"1": "unsure", "2": "remove", "3": "include"},
        "朱鷺",
        "new_search",
    )
)
@example(
    (
        SearchState(topic="朱鷺"),
        (
            Mention("licence", "CC BY-NC"),
            Mention("all", "取消所有條件", cue="any"),
            Mention("licence", "CC BY", ("cc-by",)),
            Mention("all", "其他不變", cue="keep"),
        ),
        {"1": "unsure", "2": "unsure", "3": "topic", "4": "unsure"},
        "CC BY-NC",
        "new_search",
    )
)
@EXAMPLES
@given(turns())
def test_every_mention_has_exactly_one_place(turn):
    """Check the same generated turn from the reply and state sides."""
    state, mentions, roles, topic, kind = turn
    applied = apply_roles(state, mentions, roles, topic, kind)
    check_placements(turn, applied)
    check_visible(state, mentions, applied)
    check_state_from_placements(turn, applied)
    check_only_requested_values(turn, applied.state)
    check_wording(turn, applied)
    check_new_topic(turn, applied)


def check_placements(turn, applied):
    state, mentions, roles, topic, _ = turn
    slots = numbered(mentions)
    assert applied.placed.keys() == slots.keys()
    left_out = [
        mention
        for number, mention in slots.items()
        if applied.placed[number] in {"notice", "text", "ended"}
    ]
    named = "".join(applied.notices).casefold()
    assert all(mention.text.casefold() in named for mention in left_out)
    if left_out:
        assert applied.notices
    for number, mention in slots.items():
        role = roles.get(number)
        if applied.placed[number] == "state":
            check_committed(applied, slots, roles, number, state)
        elif applied.placed[number] == "topic":
            assert role == "topic" or runs_on(mention, topic)
        check_place(applied.placed[number], mention, applied.state)


@settings(max_examples=100)
@given(STATES, st.sampled_from(CUES["place"]), st.data())
def test_a_second_name_of_an_area_changes_nothing(state, cue, data):
    name = Mention("place", "宜蘭", (f"county:{YILAN}",), cue)
    role = data.draw(st.sampled_from(allowed_roles(name, state)))
    kind = data.draw(st.sampled_from(sorted(SEARCH_KINDS)))
    alone = apply_roles(state, (name,), {"1": role}, "朱鷺", kind)

    names = name, Mention("place", "Yilan", name.values)
    roles = role, data.draw(st.sampled_from((role, "unsure")))
    if data.draw(st.booleans()):
        names, roles = names[::-1], roles[::-1]
    numbers = dict(zip("12", roles, strict=True))
    both = apply_roles(state, names, numbers, "朱鷺", kind)
    assert both.state == alone.state
    assert {*both.placed.values()} == {*alone.placed.values()}


def shown_as_filter(state, mention):
    """Whether the condition row has the value of the mention.

    "Since 2009" names 2009, although it has no end.
    """
    condition = getattr(state, mention.field, None)
    if condition is None:
        return False
    if mention.field == "time":
        ends = enumerate((condition.start, condition.end))
        return ends_match(state, mention, [side for side, end in ends if end])
    return bool({*mention.values} & {*condition.include, *condition.exclude})


def check_visible(state, mentions, applied):
    """A condition shows each mention, or the reply names it.

    Only a lift and a "keep" may do nothing without a word: 不限時間 and
    年份照舊 when no period is in force.
    """
    texts = "".join(applied.notices).casefold()
    assert all(mention.text.casefold() in texts for mention in applied.named)
    # The trace counts these.
    named = {(mention.field, mention.text) for mention in applied.named}
    fields = {
        field
        for search in (state, applied.state)
        for field, *_ in changes.conditions(search)
    }
    for mention, place in zip(mentions, applied.placed.values(), strict=True):
        if (mention.field, mention.text) in named:
            continue
        if mention.field == "other" and mention.anchor:
            # 學校附近 needs no notice, because the school is in the topic.
            assert place in {"notice", "topic"}
            assert mention.anchor.feature in applied.state.topic
        elif place == "topic":
            assert shown_as_filter(applied.state, mention)
        elif mention.cue in {"any", "keep"}:
            assert place == "state"
        elif place != "order":
            # The search has the condition, or lost it in this turn.
            assert place == "state"
            assert fields & {mention.field, "unapplied_time"}


def test_a_name_that_is_also_a_filter_needs_no_notice():
    pdf = Mention("formats", "PDF", ("PDF",))
    roles = {"1": "topic", "2": "only"}
    applied = apply_roles(
        SearchState(), (pdf, pdf), roles, "PDF readers", "new_search"
    )
    assert applied.placed == {"1": "topic", "2": "state"}
    assert (applied.notices, applied.named) == ((), ())


@st.composite
def messages(draw):
    """Write a message and answer it as the schema permits."""
    written = [text for values in VALUES.values() for text, _ in values]
    written += [mention.text for field in OTHERS.values() for mention in field]
    words = st.sampled_from([*written, *("朱鷺", "ibis", "水獺") * 4])
    parts = draw(st.lists(words, min_size=1, max_size=5))
    query = draw(st.sampled_from(("", " ", "，", "的", "和"))).join(parts)
    state = draw(STATES)
    mentions = read_mentions(query, CLOCK, committed_year(state.time, query))
    roles = {
        key: draw(st.sampled_from(allowed_roles(mention, state)))
        for key, mention in numbered(mentions[:MAX_MENTIONS]).items()
        if not says_to_keep(state, mention)
    }
    kinds = SEARCH_KINDS if state.has_search else ("new_search",)
    return query, state, mentions, roles, draw(st.sampled_from(kinds))


TWICE_NEAR = "1999年附近附近"


@example(
    (
        TWICE_NEAR,
        SearchState(),
        read_mentions(TWICE_NEAR, CLOCK),
        {"1": "unsure", "2": "unsure", "3": "topic"},
        "new_search",
    ),
    False,
    ("keep",) * 9,
)
@EXAMPLES
@given(
    messages(), st.booleans(), st.tuples(*[st.sampled_from(LIMIT_ROLES)] * 9)
)
def test_a_topic_from_the_message_hides_no_mention(
    message, own_topic, answers
):
    """The topic is the message, or what the code leaves of it."""
    query, state, mentions, roles, kind = message
    schema = reply_schema(state, mentions, {}, query=query)
    reply = with_usual({"kind": kind, "roles": roles, "topic": query}, schema)
    if limits := reply.get("limits"):
        reply["limits"] = dict(zip(limits, answers, strict=False))
    read = read_reply(
        json.dumps(reply),
        query,
        state,
        mentions,
        {},
        Reading(own_topic=own_topic),
    )
    # A name that is only a word is no longer among them.
    found = read.mentions
    applied = apply_roles(
        state, found, read.roles, read.topic, read.kind, read.limits
    )
    check_visible(state, found, applied)
    for field, role in read.limits.items():
        left = held(state, field) if role == "keep" else None
        assert held(applied.state, field) == left


def check_state_from_placements(turn, applied):
    state, mentions, roles, topic, kind = turn
    slots = numbered(mentions)
    # The state offers the areas of 嘉義, and every phrase about the place
    # decides whether 嘉義 is also a word of the subject.
    offered = {"place"} if applied.state.place_choices else set()
    kept = {
        n: role
        for n, role in roles.items()
        if applied.placed[n] != "notice" or slots[n].field in offered
    }
    # Without its role, a name would take the one of the area's other name.
    kept |= {n: roles[n] for n in roles if role_of(n, slots, kept) != "unsure"}
    fields = {"time", "formats", "extensions", "place", *CATALOG_FIELDS}
    assert (
        apply_roles(state, mentions, kept, topic, kind).state == applied.state
    )
    if kind not in SEARCH_KINDS:
        assert applied.state == state
        assert set(applied.placed.values()) <= {"notice"}
    edited = {
        mention.field: mention.cue
        for mention, place in zip(mentions, applied.placed.values())
        if place in EDITS
    }
    ended = kind == "new_search" or "all" in edited
    base = SearchState() if ended else state
    if edited.get("all") == "keep":
        base = state
    if applied.state != state:
        for field in fields - {*edited}:
            assert held(applied.state, field) == held(base, field)


def check_only_requested_values(turn, after):
    state, mentions, roles, _, _ = turn
    asked = {"include": set(), "exclude": set()}
    for number, mention in enumerate(mentions, 1):
        role = roles.get(str(number))
        side = "include" if role in {"also", "only"} else role
        if side in asked:
            asked[side].update(mention.values)
    for field in ("formats", "extensions"):
        for side, values in asked.items():
            before = set(getattr(getattr(state, field), side, ()))
            now = set(getattr(getattr(after, field), side, ()))
            assert now <= before | values


def check_wording(turn, applied):
    _, mentions, roles, _, _ = turn
    permitted = {
        "exclude": {"exclude", "remove"},
        "remove": {"remove"},
        "any": {"remove"},
        "nearby": {"include", "near"},
        # Beside "since 1999", include and from mean the same.
        "from": {"include", "from", "remove"},
        "until": {"include", "until", "remove"},
        "whole": {"include", "remove"},
    }
    for number, mention in enumerate(mentions, 1):
        key = str(number)
        if applied.placed[key] == "state" and mention.cue in permitted:
            role = role_of(key, numbered(mentions), roles)
            assert role in permitted[mention.cue]


def check_new_topic(turn, applied):
    state, mentions, roles, topic, _ = turn
    if applied.state.topic in {"", state.topic}:
        return
    kept = [
        mention.text
        for role, mention in numbered(mentions).items()
        if roles.get(role) == "topic"
    ]
    for number, mention in enumerate(mentions, 1):
        if (
            applied.placed[str(number)] not in {"topic", "text"}
            and not any(mention.text in text for text in kept)
            and not runs_on(mention, topic or "")
        ):
            assert mention.text not in applied.state.topic


def test_state_survives_the_public_wire():
    applied = run("2016年花蓮的朱鷺", ["include"] * 2, "朱鷺", "new_search")
    wire = json.loads(applied.state.model_dump_json())
    assert SearchState.model_validate(wire) == applied.state
