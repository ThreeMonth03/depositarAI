"""Complete research subjects and handle topic changes across turns."""

import json

import pytest

from search.api.conversation.planner_models import TurnPlan
from search.api.conversation.wire_types import SearchState
from search.api.conversation.worker import RETRY_NOTES
from search.catalog.policy import CATALOG_FIELDS
from tests.support.conversation_http import (
    RESEARCH_QUERY,
    ConversationHTTPCase,
    research_output,
    slot_replies,
)
from tests.support.dataset_fixtures import PLAN, include
from tests.support.dataset_fixtures import formats as format_state

pytestmark = [pytest.mark.web, pytest.mark.web_common]


class ConversationHTTPTests(ConversationHTTPCase):
    def test_long_file_requests_keep_whole_subject_clauses_and_filters(self):
        clarification = {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": "missing_topic",
        }
        for first, subject, clauses, endings, coverage in (
            (
                "Find CSV files for harbor acoustics",
                "harbor acoustics",
                "hydrophone,wharf,breakwater,tidal,bathymetry,mooring,"
                "waveguide,seabed,dredging,berth,shallow,swell,buoy,pier,"
                "current,echo,beacon,pulse,median,sensor,range,turbidity,"
                "datum,transducer,spectra,basin,dock,slope,flume,channel,"
                "marina,shoal,logbook,estuary,transect,jetty,scour,sonar,"
                "velocity,amplitude,azimuth,frequency,attenuation,"
                "diffraction,calibration,offset,sampling,clipping,gain,"
                "bandwidth",
                (
                    "receiver calibration and frequency noise for "
                    "outer breakwater sensors",
                    "receiver calibration and low frequency noise for "
                    "outer breakwater sensors",
                ),
                "2020 to 2021",
            ),
            (
                "找港灣聲學監測的 CSV 檔",
                "港灣聲學監測",
                "碼頭,水聽器,防波堤,潮位,測深,繫纜,波導,海床,浚挖,泊位,"
                "淺灘,長浪,浮標,棧橋,洋流,回波,信標,脈衝,中位數,感測器,"
                "距離,濁度,基準面,換能器,頻譜,水池,船塢,坡度,水槽,航道,"
                "遊艇碼頭,沙洲,航海日誌,河口,剖面線,導流堤,沖刷,聲納,流速,"
                "振幅,方位角,頻率,衰減,繞射,校準,偏移,取樣,削峰,增益,頻寬",
                (
                    "接收器校準與低頻噪音" * 31 + "近岸聲學監測",
                    "接收器校準與低頻噪音" * 31 + "潮間帶與近岸聲學監測",
                ),
                "2020 至 2021 年",
            ),
        ):
            for size, ending in zip((508, 512), endings, strict=True):
                query = ",".join((first, clauses, ending, coverage))
                self.assertEqual(size, len(query))
                for plan in (
                    clarification,
                    {"error": "planner_extension_limit"},
                ):
                    with self.subTest(subject=subject, size=size, plan=plan):
                        self.backend.plan = plan
                        result = self.assert_condition_search(
                            query,
                            formats=format_state(["CSV"]),
                            time={"start": "2020-01-01", "end": "2021-12-31"},
                        )
                        self.assertEqual(
                            ", ".join((subject, *clauses.split(","))),
                            result["state"]["topic"],
                        )

    def test_open_direction_recovers_the_research_subject(self):
        self.backend.plan = {
            **PLAN,
            "action": "clarify",
            "reason": "missing_topic",
            "topic": None,
        }
        for query, topic, formats in (
            (
                "我在研究夜間光害，先幫我想想可以找哪一類資料，只要 CSV",
                "夜間光害",
                format_state(["CSV"]),
            ),
            (
                "I'm studying estuary erosion; first help me think about "
                "which kind of dataset to look for.",
                "estuary erosion",
                None,
            ),
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                value = self.send(query=query).json()
                self.assertEqual("ok", value["status"], value)
                (retrieval,) = [
                    payload
                    for op, payload, _ in self.backend.calls
                    if op == "retrieve"
                ]
                self.assertEqual(topic, retrieval["query"])
                self.assertIn(
                    "先搜尋你的研究主題。你可以再指定想深入的方向。",
                    value["notices"],
                )
                self.assertEqual(
                    formats, retrieval["conditions"].get("formats")
                )
                operations = [op for op, _, _ in self.backend.calls]
                self.assertEqual(1, operations.count("conversation_plan"))

    @slot_replies("start", "end", "include_add", "include_add", "exclude")
    def test_new_topic_reuses_explicit_coverage_and_file_format(self):
        years = {"start": "2011", "end": "2016"}
        formats = format_state(["CSV", "JSON"], exclude=["PDF"], mode="all")
        self.use_model_output(
            topic="果園病蟲害",
            time=years,
            formats=include("CSV", "JSON", exclude=["PDF"], mode="all"),
        )
        seed = self.send(
            query="2011 到 2016 年的果園病蟲害，CSV 和 JSON 都要，排除 PDF"
        )
        self.assertEqual("ok", seed.json()["status"], seed.text)
        previous = seed.json()["state"]
        self.assertEqual(years, previous["time"])
        self.assertEqual(formats, previous["formats"])
        for command in (
            "年份和格式照舊",
            "年代與檔案格式維持原樣",
            "沿用剛才的年份與格式",
            "留用舊條件，期間及格式都照舊",
            "維持原本的時間跟資料格式",
            "原本的年份及原本的格式都沿用",
            "先前的年代、格式保持不變",
            "年份照舊並維持原本的格式",
            "請保留原來的期間以及檔案格式",
            "沿用原本的檔案格式和涵蓋年份",
            "保留剛剛的時間，維持原本的格式",
            "年代照舊、其他事項以及格式維持",
        ):
            with self.subTest(command=command):
                self.backend.calls.clear()
                self.use_model_output(
                    topic="候鳥遷徙",
                    time="keep",
                    formats=include(
                        "CSV", "JSON", exclude=["PDF"], mode="all"
                    ),
                )
                reply = self.send(
                    query=f"換成候鳥遷徙，{command}", state=previous
                ).json()
                self.assertEqual("ok", reply["status"], reply)
                payload = next(
                    p for op, p, _ in self.backend.calls if op == "retrieve"
                )
                self.assertEqual("候鳥遷徙", payload["query"])
                self.assertEqual(years, reply["state"]["time"])
                self.assertEqual(formats, reply["state"]["formats"])
                self.assertEqual(formats, payload["conditions"]["formats"])
                self.assertEqual(
                    {"start": "2011-01-01", "end": "2016-12-31"},
                    payload["conditions"]["time"],
                )

    def test_new_topic_accepts_identical_planned_conditions(self):
        years = {"start": "2012", "end": "2017"}
        groups = format_state(["CSV", "JSON"], exclude=["ZIP"], mode="all")
        self.backend.plan = {
            **PLAN,
            "topic": "河口鹽度",
            "time_op": "set",
            "time": years,
            "formats": include("CSV", "JSON", exclude=["ZIP"], mode="all"),
        }
        previous = self.send(
            query="查 2012 至 2017 年的河口鹽度，CSV 和 JSON 都要，排除 ZIP"
        ).json()["state"]
        self.assertEqual(years, previous["time"])
        self.assertEqual(groups, previous["formats"])
        self.backend.plan["topic"] = "潮位觀測"
        for query in (
            "格式和年份得跟上次相同，改找潮位觀測",
            "請照之前的年份和格式查潮位觀測",
            "改查潮位觀測，之前的期間及檔案格式一樣",
            "查潮位觀測，日期和格式跟前次一致",
        ):
            with self.subTest(query=query):
                self.assert_retrieved_conditions(
                    query, previous, "潮位觀測", time=years, formats=groups
                )

    def assert_research_plan(self, query, partial, topic, generate):
        self.backend.calls.clear()
        generate.reset_mock()
        generate.side_effect = [
            research_output(partial),
            research_output(topic),
        ]
        response = self.send(query=query)
        self.assert_research_retrieval(response, topic)
        self.assertEqual(2, generate.call_count)
        self.assertTrue(
            generate.call_args.args[0].endswith(
                RETRY_NOTES["planner_incomplete_topic"]
            )
        )

    def assert_research_retrieval(self, response, topic):
        self.assertEqual(200, response.status_code, response.text)
        value = response.json()
        self.assertEqual("ok", value["status"], value)
        self.assertEqual(topic, value["plan"]["topic"])
        self.assertEqual(topic, value["state"]["topic"])
        self.assertEqual(
            {"start": "2016-09-18", "end": "2026-09-18"},
            value["state"]["time"],
        )
        self.assertEqual(
            format_state(exclude=["PDF"]), value["state"]["formats"]
        )
        self.assertEqual(
            [(topic, value["state"]["time"], value["state"]["formats"])],
            [
                (
                    p["query"],
                    p["conditions"]["time"],
                    p["conditions"]["formats"],
                )
                for op, p, _ in self.backend.calls
                if op == "retrieve"
            ],
        )
        return value

    @slot_replies("exclude")
    def test_planner_retries_omitted_subjects_in_research_narratives(self):
        generate = self.enterContext(self.mock_planner())
        for query, partial, topic in (
            (
                RESEARCH_QUERY,
                "台灣東部海岸珊瑚白化",
                "台灣東部海岸 珊瑚白化 海水溫度",
            ),
            (
                "我在做海岸報告，研究主題是嘉義沿岸潮位與地層下陷的關聯，"
                "要近十年資料，最好免登入下載，不要 PDF。",
                "嘉義沿岸潮位",
                "嘉義沿岸潮位 地層下陷",
            ),
            (
                "我是專題小組的成員，我想研究南投山區降雨和土石流的關係，"
                "請找近十年且採開放授權的資料，排除 PDF。",
                "土石流",
                "南投山區降雨 土石流",
            ),
            (
                "我們這學期做專題，論文主題為綠島海流及珊瑚覆蓋率的關係，"
                "希望找近十年的英文資料，不要 PDF。",
                "綠島海流",
                "綠島海流 珊瑚覆蓋率",
            ),
            (
                "我在整理報告，主題：農業灌溉用水以及地下水位變動之間的關係，"
                "資料要近十年的且能直接下載，排除 PDF。",
                "農業灌溉用水",
                "農業灌溉用水 地下水位變動",
            ),
            (
                "我是實習生，正在分析基隆港風速、潮位、波高之間的關聯，"
                "想找近十年的資料，希望能商用，不要 PDF。",
                "基隆港風速 波高",
                "基隆港風速 潮位 波高",
            ),
            (
                "我在準備下周的簡報，研究主題是高雄的公共運輸跟空氣品質的關係，"
                "找近十年市府公開的資料，避免 PDF。",
                "高雄公共運輸",
                "高雄公共運輸 空氣品質",
            ),
            (
                "我為了環境課做調查，在探討水質與地下水水質的關聯，"
                "要近十年、可公開下載的資料，但不含 PDF。",
                "地下水水質",
                "水質 地下水水質",
            ),
            (
                "我們在準備能源政策報告，我們的研究主題為離岸風力發電"
                "以及漁業產量之間的關係，找近十年資料，排除 PDF。",
                "離岸風力發電",
                "離岸風力發電 漁業產量",
            ),
        ):
            with self.subTest(query=query):
                self.assert_research_plan(query, partial, topic, generate)

    @slot_replies("exclude")
    def test_persistent_research_omission_completes_the_first_plan(self):
        generate = self.enterContext(self.mock_planner())
        partial = "台灣東部海岸珊瑚白化"
        incomplete = research_output(partial)
        for retry in (
            incomplete,
            {"status": "incomplete"},
            {
                "status": "ok",
                "visible_output": json.dumps(
                    {
                        "action": "clarify",
                        "topic": None,
                        "time": "keep",
                        "formats": "keep",
                        "extensions": "keep",
                        "reason": "missing_topic",
                    }
                ),
            },
        ):
            with self.subTest(retry=retry):
                self.backend.calls.clear()
                generate.reset_mock()
                generate.side_effect = [incomplete, retry]
                self.assert_research_retrieval(
                    self.send(query=RESEARCH_QUERY), partial + " 海水溫度"
                )
                self.assertEqual(2, generate.call_count)

    @slot_replies("exclude")
    def test_research_retry_reuses_the_first_plans_conditions(self):
        generate = self.enterContext(self.mock_planner())
        complete = "珊瑚白化 海水溫度 台灣東部海岸"
        retry = json.loads(research_output(complete)["visible_output"])
        retry.update(time="clear", formats="clear")
        generate.side_effect = [
            research_output("台灣東部海岸珊瑚白化"),
            {"status": "ok", "visible_output": json.dumps(retry)},
        ]
        self.assert_research_retrieval(
            self.send(query=RESEARCH_QUERY), complete
        )
        self.assertEqual(2, generate.call_count)

    @slot_replies("exclude")
    def test_complete_research_topic_accepts_separate_geography(self):
        generate = self.enterContext(self.mock_planner())
        for topic in (
            "珊瑚白化 海水溫度 台灣東部海岸",
            "台灣東部 珊瑚白化 海水溫度",
        ):
            with self.subTest(topic=topic):
                self.backend.calls.clear()
                generate.reset_mock()
                generate.return_value = research_output(topic)
                self.assert_research_retrieval(
                    self.send(query=RESEARCH_QUERY), topic
                )
                self.assertEqual(2, generate.call_count)

    @slot_replies("exclude")
    def test_research_conditions_do_not_hide_an_omitted_subject(self):
        generate = self.enterContext(self.mock_planner())
        partial = "台灣東部海岸珊瑚白化"
        for tail in ("海水溫度最好有日平均。", "這輪只要有日平均。"):
            with self.subTest(tail=tail):
                self.assert_research_plan(
                    RESEARCH_QUERY.removesuffix("謝謝！") + tail,
                    partial,
                    "珊瑚白化 海水溫度 台灣東部海岸",
                    generate,
                )

    @slot_replies("exclude")
    def test_research_turn_completes_the_simplified_relationship(self):
        generate = self.enterContext(self.mock_planner())
        partial = "台灣東部海岸珊瑚白化"
        generate.return_value = research_output(partial)
        self.assert_research_retrieval(
            self.send(
                query="我最近在整理研究資料，主題是台灣東部海岸的珊瑚白化"
                "與海水溫度的關係，想找近十年的公開資料，格式不限但不要 PDF。"
            ),
            partial + " 海水溫度",
        )

    @slot_replies("exclude")
    def test_long_omitted_research_subject_is_shown_in_conditions(self):
        generate = self.enterContext(self.mock_planner())
        omitted = "農田地下水位變動"
        generate.return_value = research_output("南投稻米產量")
        value = self.assert_research_retrieval(
            self.send(
                query=f"我在寫專題，主題是南投稻米產量跟{omitted}的關係，"
                "請找近十年資料，不要 PDF。"
            ),
            "南投稻米產量",
        )
        self.assertEqual(
            [f"未套用的條件：{omitted}。", "未套用的條件：南投。"],
            value["notices"],
        )
        self.assertEqual(2, generate.call_count)

    @slot_replies("exclude")
    def test_research_search_uses_the_narrowed_scope_of_this_turn(self):
        generate = self.enterContext(self.mock_planner())
        for tail, topic in (
            ("這輪只需要降水量觀測來比對", "降雨觀測"),
            ("這次只找土石流", "土石流"),
            ("想找樣區邊界資料", "樣區邊界"),
        ):
            with self.subTest(tail=tail):
                self.backend.calls.clear()
                generate.reset_mock()
                generate.return_value = research_output(topic)
                value = self.assert_research_retrieval(
                    self.send(
                        query=f"我在寫論文，研究主題是降雨跟土石流的關係，"
                        f"{tail}，取近十年，排除 PDF。"
                    ),
                    topic,
                )
                self.assertEqual([], value["notices"])
                self.assertEqual(2, generate.call_count)

    @slot_replies("exclude")
    def test_research_topic_completion_requires_affirmative_subjects(self):
        generate = self.enterContext(self.mock_planner())
        topic = "珊瑚白化"
        for query in (
            "我在做專題，主題是珊瑚白化或海水溫度的關係，找近十年，不要 PDF。",
            "我在做專題，主題是珊瑚白化跟免登入就能下載的資料的關係，"
            "找近十年，不要 PDF。",
            "我在找《主題是珊瑚白化跟海水溫度的關係》這份資料，"
            "只要近十年，不要 PDF。",
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                generate.reset_mock()
                generate.return_value = research_output(topic)
                self.assert_research_retrieval(self.send(query=query), topic)
                self.assertEqual(2, generate.call_count)

    def test_explicit_topic_switch_starts_with_no_previous_conditions(self):
        previous = SearchState(
            topic="河川水質",
            time={"start": "2022", "end": "2022"},
            formats=format_state(["JSON"]),
            extensions=format_state(["csv"]),
            publisher=format_state(["Climate Institute"]),
            data_type=format_state(["影像"]),
            language=format_state(["中文"]),
        )
        for query, topic in (
            ("改找土地利用資料", "土地利用"),
            ("換找土地利用資料", "土地利用"),
            ("改查土地利用資料", "土地利用"),
            ("不要這個了，改找土地利用資料", "土地利用"),
            ("改找原住民保留地資料", "原住民保留地"),
            ("改找保留條件分析資料", "保留條件分析"),
            ("改找版本控制資料", "版本控制"),
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                self.backend.plan = {
                    **PLAN,
                    "action": "refine",
                    "topic": topic,
                }
                value = self.send(
                    query=query, state=previous.model_dump()
                ).json()
                self.assertEqual("ok", value["status"], value)
                self.assertEqual("new_search", value["plan"]["action"])
                self.assertEqual(
                    SearchState(topic=topic).model_dump(), value["state"]
                )
                calls = {op: data for op, data, _ in self.backend.calls}
                self.assertEqual({}, calls["retrieve"]["conditions"])
                self.assertEqual(
                    previous.model_dump(exclude=set(CATALOG_FIELDS)),
                    calls["conversation_plan"]["state"],
                )

    def test_topic_switch_respects_explicit_condition_retention(self):
        conditions = {
            "time": {"start": "2022", "end": "2022"},
            "formats": format_state(["JSON"]),
            "publisher": format_state(["Climate Institute"]),
            "language": format_state(["中文"]),
        }
        previous = {"topic": "河川水質", **conditions}
        self.backend.plan = {**PLAN, "action": "refine", "topic": "土地利用"}
        for suffix in (
            "，保留條件",
            "，沿用剛才的條件",
            "，條件不變",
            "，日期、格式和資料頁的語言條件照舊",
            "，其他條件和上次一樣",
            "，其他條件照舊就好",
            "；其他條件原樣",
        ):
            with self.subTest(suffix=suffix):
                self.assert_retrieved_conditions(
                    f"改找土地利用資料{suffix}",
                    previous,
                    "土地利用",
                    **conditions,
                )

    def test_topic_switch_supersedes_a_pending_condition_question(self):
        self.backend.plan = {**PLAN, "topic": "土地利用"}
        for previous in (
            {},
            {"topic": "潮位", "formats": format_state(["CSV"])},
        ):
            with self.subTest(previous=previous):
                self.backend.calls.clear()
                value = self.send(
                    query="改找土地利用資料",
                    pending="找 2022 年 CSV 或 2023 年 PDF 的潮位資料",
                    state=previous,
                ).json()
                self.assertEqual("ok", value["status"], value)
                self.assertEqual(
                    SearchState(topic="土地利用").model_dump(), value["state"]
                )
                payload = next(
                    p
                    for op, p, _ in self.backend.calls
                    if op == "conversation_plan"
                )
                self.assertIsNone(payload["pending"])

    def test_topic_switch_applies_new_conditions_and_keeps_narrow_edits(self):
        previous = {
            "topic": "河川水質",
            "time": {"start": "2022", "end": "2022"},
            "formats": format_state(["JSON"]),
            "language": format_state(["中文"]),
        }
        years = {"start": "2023", "end": "2023"}
        self.backend.plan = {
            **PLAN,
            "action": "refine",
            "topic": "土地利用",
            "time_op": "set",
            "time": years,
            "formats": include("CSV"),
        }
        self.assert_retrieved_conditions(
            "改找 2023 年土地利用資料，只要 CSV",
            previous,
            "土地利用",
            time=years,
            formats=format_state(["CSV"]),
        )
        self.backend.plan["topic"] = None
        self.backend.plan["formats"] = "keep"
        for query, changed in (
            ("改成 CSV", {"formats": format_state(["CSV"])}),
            ("只要 2023 年", {"time": years}),
            ("換成英文的", {}),
        ):
            with self.subTest(query=query):
                self.backend.plan["time_op"] = (
                    "set" if "time" in changed else "keep"
                )
                self.backend.plan["time"] = changed.get("time")
                expected = {**previous, **changed}
                self.assert_retrieved_conditions(
                    query, previous, expected.pop("topic"), **expected
                )

    def test_topic_completion_retains_unfilterable_area_alternatives(self):
        for query, partial, names in (
            (
                "找台北市或高雄市 2018 到 2022 年的空氣品質或水質監測資料，"
                "CSV 或 JSON，不要 ZIP，最好附測站經緯度",
                "空氣品質 水質監測",
                ("台北市", "高雄市"),
            ),
            (
                "找臺北／高雄的 2018 至 2022 年空氣品質與水質監測資料，"
                "CSV 或 JSON，不要 ZIP，最好附測站經緯度",
                "臺北 空氣品質",
                ("臺北", "高雄"),
            ),
        ):
            with self.subTest(query=query):
                time = {"start": "2018", "end": "2022"}
                plan = {
                    **PLAN,
                    "topic": partial,
                    "time_op": "set",
                    "time": time,
                    "formats": include("CSV", "JSON", exclude=["ZIP"]),
                }
                self.backend.plan = plan
                value = self.send(query=query).json()
                self.assertEqual("ok", value["status"])
                topic = value["retrieval_text"]["query"]
                for word in (*names, *partial.split()):
                    self.assertIn(word, topic)
                self.assertIsNone(value["state"].get("place"))
                self.assertIn(
                    f"未套用的條件：地區（{'、'.join(names)}）。",
                    value["notices"],
                )
                self.assertEqual(time, value["state"]["time"])
                self.assertEqual(
                    format_state(["CSV", "JSON"], exclude=["ZIP"]),
                    value["state"]["formats"],
                )

    def test_topic_completion_restores_short_coordinated_subjects(self):
        for join in ("和", "與", "及", "以及", "、"):
            with self.subTest(join=join):
                query = f"找河川水質{join}地下水水質資料"
                self.backend.calls.clear()
                self.backend.plan = {**PLAN, "topic": "河川水質"}
                value = self.send(query=query).json()
                topic = "河川水質 地下水水質"
                self.assertEqual("ok", value["status"], value["message"])
                self.assertEqual(topic, value["plan"]["topic"])
                self.assertEqual(topic, value["state"]["topic"])
                self.assertEqual(
                    [topic],
                    [
                        p["query"]
                        for op, p, _ in self.backend.calls
                        if op == "retrieve"
                    ],
                )

    def test_partial_model_topic_restores_both_research_subjects(self):
        self.backend.plan = {
            **PLAN,
            "topic": "台灣東部海岸珊瑚白化",
            "time_op": "relative",
            "relative_time": {
                "kind": "relative",
                "mode": "rolling",
                "unit": "year",
                "value": 10,
                "text": "近十年",
            },
            "formats": {"include": "keep", "exclude": ["PDF"]},
        }
        value = self.send(
            query="我最近在整理研究資料，主題是台灣東部海岸的珊瑚白化與海水溫度的關係，"
            "想找近十年的公開資料，格式不限但不要 PDF。"
        ).json()
        self.assertEqual("ok", value["status"], value["message"])
        topic = value["state"]["topic"]
        self.assertEqual(topic, value["plan"]["topic"])
        self.assertEqual("台灣東部海岸珊瑚白化 海水溫度", topic)
        self.assertEqual(
            {"start": "2016-09-18", "end": "2026-09-18"},
            value["state"]["time"],
        )
        self.assertEqual(
            format_state(exclude=["PDF"]), value["state"]["formats"]
        )
        self.assertEqual(
            [topic],
            [
                p["query"]
                for op, p, _ in self.backend.calls
                if op == "retrieve"
            ],
        )

    def test_topic_completion_keeps_the_final_topic_choice(self):
        state = SearchState(
            topic="河川水質",
            time={"start": "2020", "end": "2022"},
            formats=format_state(["CSV"], exclude=["ZIP"]),
        ).model_dump()
        for query in (
            "主題是空氣品質與水質，前面的主題不要了，改找山崩資料",
            "主題是台北或高雄的空水污染，前面的主題不要了，改找山崩資料",
        ):
            with self.subTest(query=query):
                self.assert_topic_plan(
                    query, {**PLAN, "topic": "山崩"}, "山崩", state=state
                )

        plan = {
            **PLAN,
            "action": "refine",
            "topic": None,
            "formats": include("PDF"),
        }
        value = self.assert_topic_plan(
            "找河川水質和之前一樣的資料，只要 PDF",
            plan,
            "河川水質",
            state=state,
        )
        self.assertEqual(
            {**state, "formats": format_state(["PDF"], exclude=["ZIP"])},
            value["state"],
        )
        self.assertIsNone(value["plan"]["topic"])

    def assert_topic_plan(self, query, plan, topic, *, state=None, terms=None):
        self.backend.calls.clear()
        self.backend.plan = plan
        reply = self.send(query=query, state=state or {})
        self.assertEqual(200, reply.status_code, reply.text)
        value = reply.json()
        self.assertEqual("ok", value["status"], value["message"])
        self.assertEqual(topic, value["state"]["topic"])
        self.assertEqual(plan["topic"], value["plan"]["topic"])
        self.assertEqual(
            [terms or topic],
            [
                p["query"]
                for op, p, _ in self.backend.calls
                if op == "retrieve"
            ],
        )
        return value

    def test_topic_completion_preserves_plans_with_uncertain_boundaries(self):
        for query, topic in (
            ("找台北除外的空氣品質與水質資料", "空氣品質 水質"),
            ("找台北或高雄以外的空氣品質與水質資料", "空氣品質 水質"),
            ("找空氣品質與水質資料，不要台北", "空氣品質 水質"),
            (
                "找台北或高雄的空氣品質或水質資料，不要台北",
                "高雄 空氣品質 水質",
            ),
            ("找不要台北的空氣品質與水質資料", "空氣品質 水質"),
            (
                "找《河川水質與自來水資料，年度報告》資料",
                "河川水質 自來水 年度報告",
            ),
            (
                "找「河川水質與自來水資料，年度報告」資料",
                "河川水質 自來水 年度報告",
            ),
            ("找空氣品質與水質及噪音資料", "空氣品質 水質 噪音"),
            (
                "改查臺北或高雄的空氣品質與地下水水質資料",
                "臺北 高雄 空氣品質 地下水水質",
            ),
        ):
            with self.subTest(query=query):
                self.assert_topic_plan(query, {**PLAN, "topic": topic}, topic)

    def test_topic_completion_preserves_a_quoted_title_in_retrieval(self):
        title = "《河川水質與自來水水質資料,年度報告》"
        self.assert_topic_plan(
            f"找{title}資料",
            {**PLAN, "topic": title},
            title,
            terms="河川水質與自來水水質資料 年度報告",
        )

    def test_topic_completion_omits_the_unapplied_language_condition(self):
        topic = "空氣品質 水質"
        value = self.assert_topic_plan(
            "找空氣品質與水質的英文資料", {**PLAN, "topic": topic}, topic
        )
        self.assertEqual(1, len(value["notices"]))
        self.assertIn("未套用的條件：英文", value["notices"][0])

    def test_topic_completion_leaves_condition_clauses_out_of_retrieval(self):
        for query, topic in (
            (
                "找區域人口與就業統計以及只限英語版的公開資料",
                "區域人口 就業統計",
            ),
            ("找河川水質和不需要登入就能下載的資料", "河川水質"),
            ("找空氣品質與水質以及英文資料", "空氣品質 水質"),
            ("找空氣品質與水質和免登入資料", "空氣品質 水質"),
            ("找空氣品質與水質及可下載資料", "空氣品質 水質"),
            ("找空氣品質與水質以及開放授權資料", "空氣品質 水質"),
            ("找空氣品質與水質和可商用資料", "空氣品質 水質"),
            ("找空氣品質與水質以及CSV格式資料", "空氣品質 水質"),
            ("找空氣品質與水質及逗號分隔資料", "空氣品質 水質"),
            ("找空氣品質與水質和時間不限的資料", "空氣品質 水質"),
            ("找空氣品質與水質、排除台北的資料", "空氣品質 水質"),
            ("找空氣品質與水質和公開資料", "空氣品質 水質"),
            ("找空氣品質與水質和免費資料", "空氣品質 水質"),
            ("找空氣品質與水質和最新資料", "空氣品質 水質"),
            ("找空氣品質與水質及免費資料", "空氣品質"),
            ("找空氣品質與高雄資料", "空氣品質"),
            ("找空氣品質與農業普查的資料", "空氣品質"),
            ("找空氣品質與想看漁獲資料", "空氣品質"),
            ("找空氣品質與地下水水位監測資料", "空氣品質"),
        ):
            with self.subTest(query=query, topic=topic):
                self.assert_topic_plan(query, {**PLAN, "topic": topic}, topic)

    def test_topic_completion_preserves_applied_time_and_file_conditions(self):
        topic = "空氣品質 水質"
        plan = {
            **PLAN,
            "topic": topic,
            "time_op": "set",
            "time": {"start": "2020", "end": "2022"},
            "formats": include("CSV", exclude=["ZIP"]),
        }
        value = self.assert_topic_plan(
            "找空氣品質與水質和免費資料，2020到2022年，CSV，不要ZIP",
            plan,
            topic,
        )
        self.assertEqual(plan["time"], value["state"]["time"])
        conditions = {
            "time": {"start": "2020-01-01", "end": "2022-12-31"},
            "formats": format_state(["CSV"], exclude=["ZIP"]),
        }
        self.assertEqual(conditions["formats"], value["state"]["formats"])
        self.assertEqual(
            [conditions],
            [
                p["conditions"]
                for op, p, _ in self.backend.calls
                if op == "retrieve"
            ],
        )

    def test_topic_completion_leaves_a_relative_period_out_of_the_topic(self):
        topic = "空氣品質"
        plan = {
            **PLAN,
            "topic": topic,
            "time_op": "relative",
            "relative_time": {
                "kind": "relative",
                "mode": "rolling",
                "unit": "year",
                "value": 10,
                "text": "近十年",
            },
        }
        value = self.assert_topic_plan(
            "找空氣品質與近十年的水質資料", plan, topic
        )
        self.assertEqual(
            {"start": "2016-09-18", "end": "2026-09-18"},
            value["state"]["time"],
        )

    def test_topic_completion_keeps_valid_plan_for_long_query(self):
        query = "找" + "河川水質" * 65 + "與自來水水質資料"
        for topic in ("河川水質 自來水水質", "自來水水質"):
            with self.subTest(topic=topic):
                self.assert_topic_plan(query, {**PLAN, "topic": topic}, topic)

    def test_an_excluded_place_leaves_a_kept_topic(self):
        self.backend.plan = {**PLAN, "action": "refine", "topic": None}
        before = {"topic": "臺北市 河川", "formats": format_state(["CSV"])}
        value = self.send(query="排除台北市", state=before).json()
        self.assertEqual("ok", value["status"], value)
        self.assertEqual("河川", value["state"]["topic"])
        self.assertEqual(format_state(["CSV"]), value["state"]["formats"])
        plan = TurnPlan.model_validate(value["plan"])
        self.assertEqual(
            value["state"],
            plan.apply(SearchState.model_validate(before)).model_dump(),
        )
        # Nothing but the excluded place: ask for a subject instead.
        value = self.send(
            query="除了台北市以外", state={"topic": "台北市"}
        ).json()
        self.assertEqual(
            ("ok", "none", "台北市"),
            (value["status"], value["reason"], value["state"]["topic"]),
        )
