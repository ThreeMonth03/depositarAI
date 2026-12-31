"""A search also looks for the words of a message that its topic lost."""

import asyncio
from dataclasses import replace

import pytest

from depositarai.api.conversation import actions
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.execute.ranking_text import message_words
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.public_replies import MESSAGES
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.retrieval.schemas import RetrievalText
from depositarai.reranker.contract import validate_request
from tests.api.conversation.fixtures.agents import SETTINGS
from tests.support.dataset_fixtures import (
    IDS,
    ConversationFixture,
    csv_context,
    in_memory,
    report,
)

BRIDGES = "吊橋那次健檢的現場照片，要 PDF"


@pytest.fixture
def site(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    backend = ConversationFixture()
    backend.english = {"topic_en": ["site photos"]}
    engine = ConversationEngine(SETTINGS, backend)

    def send(request, **plan):
        if plan:
            backend.plan = {"kind": "new_search", **plan}
        if isinstance(request, str):
            request = TurnRequest(query=request)
        backend.calls.clear()
        reply = asyncio.run(engine.turn(request, "test"))
        payloads = [p for op, p, _ in backend.calls if op == "retrieve"]
        return reply, payloads

    send.backend = backend
    return send


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Air samples over the last decade", "Air samples"),
        ("Bicycle counts since the beginning of 2015", "Bicycle counts"),
        ("survey at the end of 2018", "survey"),
        ("Tide charts from the end of 2018 until 2020", "Tide charts"),
    ],
)
def test_a_period_does_not_return_as_extra_search_words(site, query, expected):
    request = TurnRequest(
        query=query,
        context={
            "reference_time": "2026-12-31T00:00:00Z",
            "timezone": "Asia/Taipei",
        },
    )
    reply, (payload,) = site(request, topic=query)
    assert reply.state.topic == expected
    assert payload["query"] == expected


def test_a_period_does_not_hide_the_study_beside_it(site):
    query = "Cliff survey photos at the end of 2018"
    _, (payload,) = site(query, topic="photos")
    assert payload["query"] == "photos Cliff survey photos"


def test_words_that_the_topic_lost_are_looked_for(site):
    reply, (payload,) = site(BRIDGES, topic="現場照片")
    assert payload["query"] == "現場照片 吊橋那次健檢的現場照片"
    # The translation is of the topic, without another request.
    assert payload["alternates"] == ["site photos"]
    assert reply.state.topic == "現場照片"
    assert reply.state.formats.include == ["PDF"]
    # The page shows no word of the message twice, and no text of the search.
    assert reply.search_words.your_words == "現場照片"
    assert reply.search_words.also_looked_for == []
    assert reply.ranking_query is None


@pytest.mark.parametrize(
    ("message", "topic"),
    [
        ("有沒有吊橋健檢的資料？", "吊橋健檢"),
        ("Do you have data about bridge inspections?", "bridge inspections"),
        ("吊橋健檢 PDF", "吊橋健檢"),
        ("吊橋健檢的現場照片", "吊橋健檢的現場照片"),
    ],
)
def test_a_topic_with_all_words_is_looked_for_alone(
    site, message, topic, monkeypatch
):
    site(message, topic=topic)
    sent = site.backend.calls[:]
    assert [p["query"] for op, p, _ in sent if op == "retrieve"] == [topic]
    monkeypatch.setattr(actions, "_first_words", lambda *_: "")
    site(message, topic=topic)
    assert [call[:2] for call in sent] == [
        call[:2] for call in site.backend.calls
    ]


@pytest.mark.parametrize(
    "message",
    [
        "除了水庫以外的現場照片，吊橋健檢的",
        "吊橋健檢的現場照片，水庫的不要",
        "吊橋健檢的現場照片，請不要水庫的",
        "吊橋健檢的現場照片，跳過水庫",
        "吊橋健檢的現場照片，跟水庫無關的",
        "不找水庫了，改找吊橋健檢的現場照片",
        "吊橋健檢的現場照片，PDF 的請剔除",
        "吊橋健檢的現場照片，不要北部的",
        "site photos of bridge inspections, not the reservoirs",
        "site photos of bridge inspections excluding reservoirs",
        "I don't want reservoirs, I want site photos of bridge inspections",
        "site photos of bridge inspections instead of reservoirs",
        "site photos of bridge inspections -reservoirs",
    ],
)
def test_a_message_that_refuses_something_brings_no_words(site, message):
    topic = "site photos" if message.isascii() else "現場照片"
    _, (payload,) = site(message, topic=topic)
    assert payload["query"] == topic


def test_a_format_in_a_name_belongs_to_the_words(site):
    message, topic = "PDF 閱讀器課程的教學錄影", "教學錄影"
    _, (payload,) = site(message, topic=topic, roles={"PDF": "topic"})
    assert payload["query"] == f"{topic} {message}"


def test_a_question_whether_there_is_data_refuses_nothing(site):
    _, (payload,) = site("有沒有吊橋健檢的現場照片", topic="現場照片")
    assert payload["query"] == "現場照片 有沒有吊橋健檢的現場照片"


@pytest.mark.parametrize(
    "words",
    [
        "至少三座吊橋",
        "戶外吊橋健檢",
        "北外環吊橋健檢",
        "外來植物調查",
        "吊橋排水健檢",
        "大排整治",
        "吊橋健檢研討會",
        "討論吊橋健檢",
    ],
)
def test_a_sign_inside_another_word_refuses_nothing(site, words):
    _, (payload,) = site(f"{words}的現場照片", topic="現場照片")
    assert payload["query"] == f"現場照片 {words}的現場照片"


@pytest.mark.parametrize(
    "message",
    [
        "至少三座吊橋的現場照片，排除水庫",
        "戶外的現場照片，水庫外就好",
        "戶外現場照片，水庫以外的",
        "水庫外還有什麼現場照片",
        "水庫外環境的現場照片",
        "水庫外來自河川的現場照片",
        "現場照片，把水庫排在後面",
        "現場照片，水庫的先排一邊",
        "現場照片，先排水庫的",
        "現場照片，把台大排開",
        "少給我水庫的現場照片",
        "我討厭水庫，要現場照片",
        "現場照片，水庫討人嫌",
    ],
)
def test_a_refusal_beside_such_a_word_still_counts(site, message):
    _, (payload,) = site(message, topic="現場照片")
    assert payload["query"] == "現場照片"


@pytest.mark.parametrize("prefix", ["Anything but", "All but"])
def test_an_exception_does_not_add_the_rejected_subject(site, prefix):
    message = f"{prefix} gulls, I want the winter counts of petrels"
    _, (payload,) = site(message, topic="petrel counts")
    assert payload["query"] == "petrel counts"


@pytest.mark.parametrize(
    ("message", "words"),
    [
        ("吊橋健檢的現場照片，超過 500 筆", "吊橋健檢的現場照片"),
        (
            "吊橋健檢的現場照片，最好有座標，拍橋墩的",
            "吊橋健檢的現場照片 拍橋墩的",
        ),
        ("現場照片，超過 500 筆", ""),
    ],
)
def test_what_a_notice_says_is_not_applied_is_not_looked_for(
    site, message, words
):
    reply, (payload,) = site(message, topic="現場照片")
    assert payload["query"] == f"現場照片 {words}".strip()
    assert reply.notices


@pytest.mark.parametrize(
    ("message", "topic", "forms", "other"),
    [
        (
            "現場照片 of the yearly suspension bridge inspection campaign",
            "現場照片",
            {"english": {"topic_en": ["site photos"]}},
            "site photos",
        ),
        (
            "有沒有吊橋健檢那次用空拍機測的 LiDAR 點雲",
            "LiDAR",
            {"translation": {"topic_zh": "光達"}},
            "光達",
        ),
    ],
)
def test_the_topic_decides_the_language(site, message, topic, forms, other):
    vars(site.backend).update(forms)
    settings = replace(SETTINGS, rerank_enabled=True)
    engine = ConversationEngine(settings, site.backend)
    site.backend.plan = {"kind": "new_search", "topic": topic}
    found = report(None, count=2)
    for row, title in zip(
        found["results"], ("橋墩照片", "Pier photos"), strict=True
    ):
        row.update(title=title, notes="", tags=[])
    site.backend.retrieval = found
    reply = asyncio.run(engine.turn(TurnRequest(query=message), "test"))
    sent = [p for op, p, _ in site.backend.calls if op == "retrieve"]
    assert [p["alternates"] for p in sent] == [[other]]
    assert sent[0]["query"].startswith(topic + " ")
    assert reply.search_words.translation == other
    # Each dataset is scored with the text in its own language.
    ranked = dict(
        validate_request(p)
        for op, p, _ in site.backend.calls
        if op == "rerank"
    )
    chinese, english = sent[0]["query"], other
    if topic.isascii():
        chinese, english = english, chinese
    assert ["橋墩" in p for p in ranked[chinese]] == [True]
    assert ["Pier" in p for p in ranked[english]] == [True]


def test_the_words_of_a_link_are_not_looked_for(site):
    site.backend.scope = {"decision": "search", "exact_ids": [IDS[0]]}
    link = f"https://data.depositar.io/dataset/{IDS[0]}"
    _, (payload,) = site(f"{link} 吊橋健檢的現場照片", topic="現場照片")
    assert payload["query"] == "現場照片"


@pytest.mark.parametrize(
    ("count", "fits"), [(121, True), (122, False), (245, False)]
)
def test_a_long_message_leaves_room_for_the_dataset(site, count, fits):
    # The place, the topic and the words share the 256 characters.
    settings = replace(SETTINGS, rerank_enabled=True)
    engine = ConversationEngine(settings, site.backend)
    site.backend.plan = {"kind": "new_search", "topic": "現場照片"}
    request = TurnRequest(query="臺南市的現場照片" + "吊橋" * count)
    reply = asyncio.run(engine.turn(request, "test"))
    assert reply.status == "ok"
    calls = {op: payload for op, payload, _ in site.backend.calls}
    query, _ = validate_request(calls["rerank"])
    assert calls["retrieve"]["query"] == query
    # The reranker cuts the end of its text, where the dataset stands.
    words = " 的現場照片" + "吊橋" * count
    assert query == "臺南市 現場照片" + (words if fits else "")
    assert len(query) <= 256


@pytest.mark.parametrize("edit", ["repeat", "restore", "remove", "add"])
def test_an_edit_looks_for_the_same_words(site, edit):
    first, (payload,) = site(BRIDGES, topic="現場照片")
    edits = {
        "repeat": {"op": "repeat"},
        "restore": {"op": "restore", "state": first.state},
        "remove": {"op": "remove", "group": "formats_include"},
        "add": {
            "op": "add",
            "value": {"group": "time", "start_year": 2020, "end_year": 2021},
        },
    }
    request = ConditionEditRequest.model_validate(
        {
            "state": {"topic": "水質"} if edit == "restore" else first.state,
            "edit": edits[edit],
            "retrieval_text": first.retrieval_text,
        }
    )
    again, (repeated,) = site(request)
    assert repeated["query"] == payload["query"]
    assert again.search_words == first.search_words


TAINAN = {
    "state": {"topic": "現場照片", "place": "prefer:67000"},
    "retrieval_text": {"query": "現場照片 臺南市那次健檢"},
}


def test_an_ended_place_ends_the_words(site):
    """They can name it."""
    edit = {"op": "remove", "group": "place"}
    request = ConditionEditRequest.model_validate({**TAINAN, "edit": edit})
    reply, (payload,) = site(request)
    assert reply.state.place is None
    assert payload["query"] == "現場照片"


def test_a_chosen_place_ends_the_words(site):
    choices = {"topic": "水質", "areas": ["prefer:10010", "prefer:10020"]}
    chosen = {"group": "place_choice", "name": "嘉義", "code": "10010"}
    request = ConditionEditRequest.model_validate(
        {
            "state": {
                "topic": "嘉義 水質",
                "place_choices": {"嘉義": choices},
            },
            "edit": {"op": "add", "value": chosen},
            "retrieval_text": {"query": "嘉義 水質 嘉義那次普查的水質"},
        }
    )
    _, (payload,) = site(request)
    assert payload["query"] == "嘉義 水質"


@pytest.mark.parametrize(
    ("saved", "words"),
    [
        ("水質 那次普查", "那次普查"),
        ("水質", ""),
        ("水質普查 那次", ""),
        ("河川 水質 那次普查", ""),
    ],
)
def test_only_what_follows_the_topic_is_of_the_message(saved, words):
    text = RetrievalText(query=saved)
    assert message_words(SearchState(topic="水質"), text) == words


@pytest.fixture
def searched(site):
    first, _ = site(BRIDGES, topic="現場照片")
    return {"state": first.state, "previous_search": first.retrieval_text}


@pytest.mark.parametrize("message", ["只要 CSV", "改成 CSV", "不限格式"])
def test_a_later_filter_brings_no_words(site, searched, message):
    request = TurnRequest(query=message, **searched)
    reply, (payload,) = site(request, kind="refine")
    assert reply.state.formats != searched["state"].formats
    assert payload["query"] == "現場照片 吊橋那次健檢的現場照片"


@pytest.mark.parametrize(
    ("message", "plan"),
    [
        ("只要 CSV，謝謝", {"roles": {"CSV": "only"}}),
        ("改成 CSV，感謝您", {"roles": {"CSV": "only"}}),
        ("不要 CSV，謝謝你", {"roles": {"CSV": "exclude"}}),
        ("謝謝", {}),
    ],
)
def test_thanks_leave_the_words(site, searched, message, plan):
    request = TurnRequest(query=message, **searched)
    reply, (payload,) = site(request, kind="refine", **plan)
    assert (reply.state == searched["state"]) == (not plan)
    assert payload["query"] == "現場照片 吊橋那次健檢的現場照片"


@pytest.mark.parametrize("message", ["Remove the PDF filter", "取消 PDF 篩選"])
def test_naming_the_filter_when_removing_it_keeps_the_words(
    site, searched, message
):
    request = TurnRequest(query=message, **searched)
    reply, (payload,) = site(request, kind="refine", roles={"PDF": "remove"})
    assert reply.state.formats is None
    assert payload["query"] == "現場照片 吊橋那次健檢的現場照片"


@pytest.mark.parametrize(
    ("message", "topic", "limits"),
    [
        ("找水庫清淤的檢查表，檔案類型照舊", "檢查表", {}),
        ("find dam checklists, same format", "checklists", {}),
        ("找水庫清淤的檢查表，其他條件照舊", "檢查表", {}),
        # Only the planner knows what these words mean.
        (
            "find dam checklists, same kind of file",
            "checklists",
            {"limits": {"file format": "keep"}},
        ),
    ],
)
def test_a_new_search_that_keeps_a_filter_adds_no_words(
    site, searched, message, topic, limits
):
    request = TurnRequest(query=message, **searched)
    reply, (payload,) = site(request, kind="new_search", topic=topic, **limits)
    assert reply.state.formats == searched["state"].formats
    assert payload["query"] == topic


def test_a_new_search_adds_words_if_there_is_no_such_filter(site):
    message = "找水庫清淤的檢查表，年份照舊"
    request = TurnRequest(query=message, state={"topic": "水質"})
    _, (payload,) = site(request, kind="new_search", topic="檢查表")
    assert payload["query"].startswith("檢查表 找水庫清淤的檢查表")


def test_an_area_on_the_map_leaves_the_words(site):
    area = "bbox:121.0000000,24.0000000,122.0000000,25.0000000"
    state = {"topic": "水質", "place": area, "place_source": "map"}
    request = TurnRequest(query=BRIDGES, state=state)
    reply, (payload,) = site(request, topic="現場照片")
    assert reply.state.place == area
    assert payload["query"] == "現場照片 吊橋那次健檢的現場照片"


UNCHANGED = MESSAGES["search_unchanged"]


@pytest.mark.parametrize(
    ("message", "plan", "stays"),
    [
        # The planner gives both messages one topic.
        ("水庫清淤的現場照片", {"kind": "new_search"}, False),
        ("想看人的現場照片", {"kind": "refine"}, False),
        ("吊橋那次健檢的現場照片", {"kind": "new_search"}, True),
    ],
)
def test_other_words_beside_the_topic_change_the_search(
    site, message, plan, stays
):
    first, (before,) = site("吊橋那次健檢的現場照片", topic="現場照片")
    request = TurnRequest(
        query=message,
        state=first.state,
        previous_search=first.retrieval_text,
    )
    reply, (after,) = site(request, topic="現場照片", **plan)
    assert reply.state == first.state
    assert (after["query"] == before["query"]) == stays
    assert (UNCHANGED in reply.notices) == stays


def test_words_that_are_too_long_change_nothing(site):
    request = TurnRequest(
        query="吊橋" * 200 + "的現場照片",
        state={"topic": "現場照片"},
        previous_search={"query": "現場照片"},
    )
    reply, (payload,) = site(request, topic="現場照片")
    assert payload["query"] == "現場照片"
    assert UNCHANGED in reply.notices


def test_a_later_place_keeps_the_words(site, searched):
    request = TurnRequest(query="只要臺南市的", **searched)
    reply, (payload,) = site(
        request, kind="refine", roles={"臺南市": "include"}
    )
    assert reply.state.place
    assert payload["query"] == "現場照片 吊橋那次健檢的現場照片"


@pytest.mark.parametrize(
    ("message", "plan", "query"),
    [
        ("還要有檢查表", {"topic": "檢查表"}, "現場照片 檢查表"),
        ("那檢查表呢", {"kind": "replace", "topic": "檢查表"}, "檢查表"),
        ("那檢查表呢", {"kind": "new_search", "topic": "檢查表"}, "檢查表"),
        # A topic that begins like the one before is another topic, too.
        (
            "現場照片檔",
            {"kind": "replace", "topic": "現場照片檔"},
            "現場照片檔",
        ),
        ("不要吊橋的", {}, "現場照片"),
        ("不要吊橋的，只要 CSV，謝謝", {}, "現場照片"),
        ("不要之前的", {}, "現場照片"),
        ("Not those ones, thanks", {}, "現場照片"),
        ("想看人的現場照片，謝謝", {}, "現場照片"),
        ("不是吊橋，是涵洞", {"topic": "涵洞"}, "現場照片 涵洞"),
        ("不用限定那次健檢，都可以", {}, "現場照片"),
        ("我是說水庫的", {"kind": "replace", "topic": "水庫"}, "水庫"),
        ("最好有座標", {}, "現場照片"),
    ],
)
def test_a_later_message_that_says_more_ends_the_words(
    site, searched, message, plan, query
):
    request = TurnRequest(query=message, **searched)
    _, (payload,) = site(request, **{"kind": "refine", **plan})
    assert payload["query"] == query


def test_a_later_message_with_another_place_ends_the_words(site):
    request = TurnRequest(
        query="改成高雄市",
        state=TAINAN["state"],
        previous_search=TAINAN["retrieval_text"],
    )
    reply, (payload,) = site(request, kind="refine", roles={"1": "include"})
    assert reply.state.place != "prefer:67000"
    assert payload["query"] == "高雄市 現場照片"


def test_a_later_filter_that_is_not_applied_keeps_the_words(site, searched):
    request = TurnRequest(query="只要 CSV", **searched)
    reply, (payload,) = site(request, kind="refine", roles={"CSV": "unsure"})
    assert reply.notices
    assert reply.state == searched["state"]
    assert payload["query"] == "現場照片 吊橋那次健檢的現場照片"


@pytest.mark.parametrize(
    ("message", "topic"),
    [("回到河川那次", "現場照片 河川"), ("只要 CSV", "現場照片")],
)
def test_an_earlier_search_does_not_get_the_words_of_this_one(
    site, searched, message, topic
):
    before = SearchState(topic=topic)
    request = TurnRequest(query=message, earlier_searches=[before], **searched)
    reply, (payload,) = site(request, kind="refine", back_to=1)
    assert reply.state.topic == topic
    assert payload["query"] == topic


def test_a_column_is_compared_with_the_topic_alone(site):
    def retrieve(payload, settings):
        found = report(payload["query"], count=1)
        found["manifest_sha256"] = settings.manifest_sha256
        (row,) = found["results"]
        headers = ["健檢編號", "橋墩混凝土抗壓強度值"]
        row["resource_context"] = [
            csv_context(row["url"], row["dataset_id"], "a.csv", headers)
        ]
        return found

    site.backend.retrieve.side_effect = retrieve
    message = "吊橋那次的健檢編號，和混凝土抗壓強度"
    reply, _ = site(message, topic="混凝土抗壓強度")
    (file,) = reply.search.cards[0].resource_context
    assert file.matching_columns == [0, 1]
