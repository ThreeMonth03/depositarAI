"""Build the bilingual text used for retrieval and reranking."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from search.api.conversation.check.action import _committed_topics
from search.api.conversation.commit import CommittedSearch, PreparedTurn
from search.api.conversation.english_regions import UNSUPPORTED_REGIONS
from search.api.conversation.execute.search import _retrieval_text
from search.api.conversation.places import resolve_area
from search.api.conversation.planner_models import TurnPlan
from search.api.conversation.wire_types import SearchState, TurnRequest
from search.api.retrieval.engine import RetrievalEngine, ranking_queries
from search.api.shared import catalog
from search.catalog.bundle import CatalogBundle
from search.planning.conditions import REGION_ALIASES
from tests.support.conversation_http import CLOCK, ConversationHTTPCase
from tests.support.dataset_fixtures import KEY, PLAN, report

pytestmark = pytest.mark.image

TAIPEI_CODE = "63000"
TAIPEI = f"prefer:{TAIPEI_CODE}"
TAIPEI_FILTER = f"county:{TAIPEI_CODE}"
NORTH = "region:北部"
SOUTH = "region:南部"
KAOHSIUNG_CODE = "64000"
KAOHSIUNG = f"prefer:{KAOHSIUNG_CODE}"
KAOHSIUNG_FILTER = f"county:{KAOHSIUNG_CODE}"


def rank_text(query, topic, area, forms, *, chinese=None, catalog=False):
    request = TurnRequest(query=query)
    state = SearchState(topic=topic, place=area)
    plan = TurnPlan(
        action="new_search",
        topic=topic,
        topic_zh=chinese,
        time_op="keep",
        time=None,
        formats="keep",
        reason="none",
    )
    translate = AsyncMock(return_value=forms)
    committed = CommittedSearch(plan, state, [])
    texts = asyncio.run(
        _retrieval_text(
            request,
            committed,
            PreparedTurn(plan=plan, translate=translate),
            catalog if callable(catalog) else Mock(return_value=catalog),
        )
    )
    assert committed.state.topic == topic
    assert committed.state.place == area
    return texts, translate


@pytest.mark.parametrize(
    ("alias", "region"),
    [
        (alias, region)
        for alias, region in REGION_ALIASES.items()
        if region not in UNSUPPORTED_REGIONS
    ],
)
def test_chinese_alias_is_removed_before_translation(alias, region):
    topic = f"{alias}的溫室用電"
    query = f"找{topic}"
    area, omitted, _ = resolve_area(query)
    assert area == f"region:{region}"
    assert omitted is None
    texts, translate = rank_text(
        query, topic, area, ("greenhouse electricity use",)
    )
    translate.assert_awaited_once_with("溫室用電")
    assert texts.query == "溫室用電"
    assert texts.query_en == ["greenhouse electricity use"]


@pytest.mark.parametrize(
    ("alias", "chinese"),
    [
        ("Northern Taiwan", "台灣北部的溫室用電"),
        ("Taiwan’s north", "台灣 溫室用電"),
        ("the northern part of Taiwan", "台灣的北部溫室用電"),
        ("northern Taiwanese counties", "北臺灣溫室用電"),
    ],
)
def test_english_alias_and_planned_chinese_alias_are_removed(alias, chinese):
    topic = f"greenhouse electricity use in {alias}"
    area, omitted, _ = resolve_area(topic)
    assert area == NORTH
    assert omitted is None
    texts, translate = rank_text(
        f"Find {topic}",
        topic,
        area,
        ("溫室用電",),
        chinese=chinese,
    )
    translate.assert_awaited_once_with("greenhouse electricity use")
    rows = [
        {"title": "Greenhouse meters", "tags": [], "notes": ""},
        {"title": "溫室電表", "tags": [], "notes": ""},
    ]
    assert ranking_queries(texts, rows) == [
        "greenhouse electricity use",
        "溫室用電",
    ]


@pytest.mark.parametrize(
    ("query", "topic", "subject", "form", "expected", "catalog"),
    [
        (
            "Find Taipei River levels in Taipei City",
            "Taipei River levels in Taipei City",
            "Taipei River levels",
            "臺北市的臺北河水位",
            "臺北河水位",
            False,
        ),
        (
            "找臺北市的臺北車站自行車流量",
            "臺北市的臺北車站自行車流量",
            "臺北車站自行車流量",
            "Taipei Station bike counts in Taipei City",
            "Taipei Station bike counts",
            False,
        ),
        (
            'Find "Taipei City Tree Atlas" in Taipei City',
            "Taipei City Tree Atlas in Taipei City",
            "Taipei City Tree Atlas",
            "臺北市樹木圖鑑",
            "臺北市樹木圖鑑",
            False,
        ),
        (
            "找臺北市雨聲典藏",
            "臺北市雨聲典藏",
            "臺北市雨聲典藏",
            "Rain Sounds Archive",
            "Rain Sounds Archive",
            True,
        ),
    ],
)
def test_keeps_places_that_name_the_subject(
    query, topic, subject, form, expected, catalog
):
    # A translated title can be explicitly quoted even if its source
    # wording differs from the title the user quoted.
    translation = f"《{form}》" if query.startswith('Find "') else form
    texts, translate = rank_text(
        query, topic, TAIPEI_FILTER, (translation,), catalog=catalog
    )
    translate.assert_awaited_once_with(subject)
    assert texts.query == subject
    assert (texts.query_zh or texts.query_en[0]) == (
        translation if translation != form else expected
    )


@pytest.mark.parametrize(
    ("topic", "form"),
    [
        ("Taipei City bicycle volumes", "臺北市自行車流量"),
        ("臺灣北部的溫室用電", "northern Taiwan greenhouse electricity use"),
    ],
)
def test_no_committed_place_leaves_both_forms_unchanged(topic, form):
    texts, translate = rank_text(topic, topic, None, (form,))
    translate.assert_awaited_once_with(topic)
    assert texts.query == topic
    assert (texts.query_zh or texts.query_en[0]) == form


@pytest.mark.parametrize(
    ("topic", "area", "subject", "form", "expected"),
    [
        (
            "Kaohsiung Harbor container throughput",
            KAOHSIUNG_FILTER,
            "Kaohsiung Harbor container throughput",
            "高雄港貨櫃吞吐量",
            "高雄港貨櫃吞吐量",
        ),
        (
            "高雄市的高雄港裝卸量",
            KAOHSIUNG_FILTER,
            "高雄港裝卸量",
            "kaohsiung harbour cargo volumes in Kaohsiung City",
            "kaohsiung harbour cargo volumes",
        ),
        (
            "臺北市立動物園入園人數",
            TAIPEI_FILTER,
            "臺北市立動物園入園人數",
            "Taipei Zoo visitors",
            "Taipei Zoo visitors",
        ),
        (
            "臺北盆地地下水",
            TAIPEI_FILTER,
            "臺北盆地地下水",
            "Taipei Basin groundwater",
            "Taipei Basin groundwater",
        ),
        (
            "Taipei Basin groundwater in Taipei City",
            TAIPEI_FILTER,
            "Taipei Basin groundwater",
            "臺北市的臺北盆地地下水",
            "臺北盆地地下水",
        ),
        (
            "Taipei Zoo",
            TAIPEI_FILTER,
            "Taipei Zoo",
            "臺北市立動物園",
            "臺北市立動物園",
        ),
        (
            "taipei river gauge counts in Taipei City",
            TAIPEI_FILTER,
            "taipei river gauge counts",
            "臺北河量測站計數",
            "臺北河量測站計數",
        ),
        (
            "臺北市的臺北河水情通報",
            TAIPEI_FILTER,
            "臺北河水情通報",
            "taipei river flood bulletins",
            "taipei river flood bulletins",
        ),
        (
            "臺北市的臺北捷運路網故障紀錄",
            TAIPEI_FILTER,
            "臺北捷運路網故障紀錄",
            "taipei metro network outage records",
            "taipei metro network outage records",
        ),
        (
            "台北市的台北捷运路网维修记录",
            TAIPEI_FILTER,
            "台北捷运路网维修记录",
            "taipei metro network maintenance",
            "taipei metro network maintenance",
        ),
        (
            "Formosan macaque counts in southern Taiwan",
            SOUTH,
            "Formosan macaque counts",
            "臺灣南部的臺灣獼猴數量",
            "臺灣獼猴數量",
        ),
    ],
)
def test_named_features_keep_the_bilingual_place_prefix(
    topic, area, subject, form, expected
):
    texts, translate = rank_text(topic, topic, area, (form,))
    translate.assert_awaited_once_with(subject)
    assert texts.query == subject
    assert (texts.query_zh or texts.query_en[0]) == expected


@pytest.mark.parametrize(
    ("topic", "subject", "forms"),
    [
        (
            "臺北市的紙鳶放飛次數",
            "紙鳶放飛次數",
            {"query_en": ["kite launches"]},
        ),
        (
            "kite launch counts in Taipei City",
            "kite launch counts",
            {"query_zh": "紙鳶放飛次數"},
        ),
    ],
)
def test_committed_topics_include_saved_translations(topic, subject, forms):
    turn = TurnRequest(
        query="Find kite launch data",
        state={"topic": topic, "place": TAIPEI},
        previous_search={"query": subject, **forms},
    )
    assert len(list(filter(None, _committed_topics(turn)))) == 2
    unrelated = turn.previous_search.model_copy(update={"query": "roads"})
    assert (
        len(
            list(
                _committed_topics(
                    turn.model_copy(update={"previous_search": unrelated})
                )
            )
        )
        == 1
    )


@pytest.mark.parametrize(
    ("topic", "subject", "form"),
    [
        ("臺北市的窗框高度", "窗框高度", "window frame heights"),
        (
            "window frame heights in Taipei City",
            "window frame heights",
            "窗框高度",
        ),
    ],
)
def test_explicit_qualifiers_skip_title_lookup(topic, subject, form):
    has_title = Mock(return_value=True)
    texts, _ = rank_text(
        topic, topic, TAIPEI_FILTER, (form,), catalog=has_title
    )
    assert texts.query == subject
    has_title.assert_not_called()


def filter_on(topic):
    """Commit the city that starts the topic as an area filter."""
    return {
        "place": {
            "operation": "set",
            "source": "turn",
            "text": topic[:3],
            "reference": "named",
            "role": "area",
        }
    }


class RankReplayTests(ConversationHTTPCase):
    def setUp(self):
        super().setUp()
        self.enterContext(
            patch.object(RetrievalEngine, "supports_place", True)
        )

    def test_place_free_search_can_repeat_after_unanswered_followup(self):
        backend_call = self.backend.call

        async def no_cards(operation, payload, timeout):
            if operation == "retrieve":
                return report(
                    payload["query"], count=0, conditions=payload["conditions"]
                )
            return await backend_call(operation, payload, timeout)

        self.enterContext(patch.object(self.backend, "call", no_cards))
        for query, topic, followup in (
            (
                "找臺北市的紙鳶放飛次數，只限臺北市",
                "臺北市的紙鳶放飛次數",
                "Which park hosts the most launches?",
            ),
            (
                "找台北市的河川水质监测，只限台北市",
                "台北市的河川水质监测",
                "總共有幾筆觀測紀錄？",
            ),
        ):
            with self.subTest(followup=followup):
                self.use_model_output(topic=topic, decisions=filter_on(topic))
                prior = self.send(query=query).json()
                self.assertEqual(TAIPEI_FILTER, prior["state"]["place"])
                self.assertEqual([], prior["search"]["cards"])
                self.assertNotIn(topic[:3], prior["retrieval_text"]["query"])
                self.use_model_output(
                    topic=None, action="reject", reason="off_topic"
                )
                # A saved topic that still names the area also matches.
                reply = self.send(
                    query=followup,
                    state={**prior["state"], "topic": topic},
                    previous_search=prior["retrieval_text"],
                ).json()
                self.assertEqual("ok", reply["status"], reply)
                self.assertEqual("refine", reply["plan"]["action"])
                self.assertEqual(prior["state"], reply["state"])
                self.assertEqual(
                    prior["retrieval_text"], reply["retrieval_text"]
                )

    def test_plain_text_place_change_cleans_both_rank_languages(self):
        # The former area leaves both languages; the new preference stays.
        for query, topic, followup, subject, chinese, english in (
            (
                "Find Taipei City river water quality monitoring",
                "Taipei City river water quality monitoring",
                "Switch to Kaohsiung City instead",
                "river water quality monitoring",
                "高雄市的河川水質監測",
                [],
            ),
            (
                "找台北市的河川水质监测数据",
                "台北市的河川水质监测",
                "改成高雄市",
                "高雄市 河川水质监测",
                None,
                ["river water quality monitoring in Kaohsiung City"],
            ),
        ):
            with self.subTest(followup=followup):
                self.backend.plan = {**PLAN, "topic": topic}
                first = self.send(query=query).json()
                self.assertEqual(TAIPEI, first["state"]["place"])
                self.backend.plan = {**PLAN, "action": "refine", "topic": None}
                self.backend.translation = {
                    "topic_zh": "台北市 高雄市的河川水質監測"
                }
                self.backend.english = {
                    "topic_en": [
                        "Taipei City river water quality monitoring "
                        "in Kaohsiung City"
                    ]
                }
                reply = self.send(
                    query=followup,
                    state=first["state"],
                    previous_search=first["retrieval_text"],
                ).json()
                self.assertEqual("ok", reply["status"], reply)
                self.assertEqual(KAOHSIUNG, reply["state"].get("place"))
                self.assertEqual(
                    {
                        "query": subject,
                        "query_zh": chinese,
                        "query_en": english,
                    },
                    reply["retrieval_text"],
                )

    def test_condition_replay_cleans_former_and_final_area(self):
        for topic, subject, zh, en in (
            (
                "kite launch counts in Northern Taiwan",
                "kite launch counts",
                "臺灣的紙鳶放飛次數",
                [],
            ),
            (
                "北台湾的纸鸢放飞次数",
                "纸鸢放飞次数",
                None,
                ["kite launch counts in Northern Taiwan"],
            ),
        ):
            state = {"topic": topic, "place": NORTH}
            previous = {"query": topic, "query_zh": zh, "query_en": en}
            expected_zh = "紙鳶放飛次數" if zh else None
            expected_en = ["kite launch counts"] if en else []
            for edit, area in (
                (
                    {
                        "op": "update",
                        "value": {"group": "place", "area": KAOHSIUNG_FILTER},
                    },
                    KAOHSIUNG_FILTER,
                ),
                ({"op": "remove", "group": "place"}, None),
                ({"op": "repeat"}, NORTH),
            ):
                for saved, chinese, english in (
                    (None, None, []),
                    (previous, expected_zh, expected_en),
                ):
                    with self.subTest(
                        topic=topic, edit=edit, saved=bool(saved)
                    ):
                        reply = self.client.post(
                            "/v1/turn",
                            headers={"Authorization": "Bearer " + KEY},
                            json={
                                "context": CLOCK,
                                "edit": edit,
                                "state": state,
                                "retrieval_text": saved,
                            },
                        )
                        self.assertEqual(200, reply.status_code, reply.text)
                        result = reply.json()
                        self.assertEqual(area, result["state"].get("place"))
                        self.assertEqual(
                            {
                                "query": subject,
                                "query_zh": chinese,
                                "query_en": english,
                            },
                            result["retrieval_text"],
                        )

    def test_catalog_titles_are_exact_and_indexed_once(self):
        title = "臺北市雨聲典藏 12"
        qualified = "臺北市的紙鳶放飛次數"
        tag_only = "臺北市窗框高度"
        substring_only = "臺北市布料消耗"

        class Rows:
            def __iter__(self):
                scans.append(True)
                return iter(
                    [
                        {
                            "dataset_id": "one",
                            "title": title,
                            "name": "rain",
                            "tags": [],
                        },
                        {
                            "dataset_id": "two",
                            "title": "Festival records",
                            "name": "festival",
                            "tags": [qualified, tag_only],
                        },
                        {
                            "dataset_id": "three",
                            "title": f"歷年{substring_only}統計",
                            "name": "fabrics",
                            "tags": [],
                        },
                    ]
                )

        scans = []
        catalog.clear()
        self.addCleanup(catalog.clear)
        with patch.object(
            CatalogBundle,
            "load",
            return_value=SimpleNamespace(
                documents=Rows(), condition_metadata={}, condition_values={}
            ),
        ) as load:
            for topic, expected in (
                (qualified, "紙鳶放飛次數"),
                ("台北市雨聲典藏 １２", "台北市雨聲典藏 12"),
                (tag_only, "窗框高度"),
                (substring_only, "布料消耗"),
            ):
                with self.subTest(topic=topic):
                    self.use_model_output(
                        topic=topic, decisions=filter_on(topic)
                    )
                    reply = self.send(query=f"找{topic}，只限臺北市").json()
                    self.assertEqual(
                        expected, reply["retrieval_text"]["query"]
                    )
            load.assert_called_once()
        self.assertEqual([True], scans)
