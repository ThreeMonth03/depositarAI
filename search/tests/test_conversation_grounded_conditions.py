"""Exercise condition precedence through the worker, checker and commit."""

import json
from unittest.mock import patch

from search.api.retrieval.engine import RetrievalEngine
from search.tests.conversation_test_support import ConversationHTTPCase

SUBJECT = "estuary salinity"
PRIOR_PERIOD = {"start": "2002", "end": "2022"}


def decision(text, operation="set"):
    return {"operation": operation, "source": "turn", "text": text}


def groups(*included, exclude=(), mode="any"):
    return {"mode": mode, "include": list(included), "exclude": list(exclude)}


def file_edit(*included, exclude=(), mode="any"):
    return {
        "include": {"mode": mode, "values": list(included)}
        if included
        else "keep",
        "exclude": list(exclude) or "keep",
    }


class GroundedConditionTurns(ConversationHTTPCase):
    def planned(self, query, state=None, *, status="ok", **plan):
        with self.mock_planner() as generate:
            generate.return_value = {
                "status": "ok",
                "visible_output": json.dumps(
                    {
                        "action": "refine" if state else "new_search",
                        "topic": None if state else SUBJECT,
                        "time": "keep",
                        "formats": "keep",
                        "extensions": "keep",
                        "reason": "none",
                        **plan,
                    },
                    ensure_ascii=False,
                ),
            }
            response = self.send(query=query, state=state or {})
            self.assertTrue(generate.called, query)
        self.assertEqual(200, response.status_code, response.text)
        reply = response.json()
        self.assertEqual(status, reply["status"], reply)
        return reply

    def assert_disclosed(self, reply, *values):
        text = json.dumps(reply["notices"], ensure_ascii=False)
        for value in values:
            self.assertIn(value, text)

    def assert_period(self, reply, start, end):
        actual = reply["state"]["time"]
        self.assertEqual([start, end], [actual["start"], actual["end"]])

    def test_partial_format_groups_recover_the_other_members(self):
        for clause, proposed, expected in (
            ("CSV or TSV", file_edit("CSV"), groups("CSV", "TSV")),
            ("CSV 或 TSV", file_edit("TSV"), groups("TSV", "CSV")),
            (
                "CSV only, no PDF or XLSX",
                file_edit("CSV", exclude=("PDF",)),
                groups("CSV", exclude=("PDF", "XLSX")),
            ),
            (
                "只要 CSV，不要 PDF 或 XLSX",
                file_edit("CSV", exclude=("XLSX",)),
                groups("CSV", exclude=("XLSX", "PDF")),
            ),
        ):
            with self.subTest(clause=clause):
                reply = self.planned(
                    f"{SUBJECT}; {clause}",
                    formats=proposed,
                    decisions={"format": decision(clause)},
                )
                actual = reply["state"]["formats"]
                for field in ("include", "exclude"):
                    self.assertCountEqual(expected[field], actual[field])

    def test_conflicting_format_members_leave_other_members_intact(self):
        for clause, proposed in (
            ("CSV, TSV but no PDF", file_edit("CSV", "TSV", "PDF")),
            ("Other than PDF, CSV or TSV", file_edit("CSV", "TSV", "PDF")),
            ("CSV 或 TSV；PDF 也不要", file_edit("CSV", "TSV", "PDF")),
            (
                "CSV or TSV, PDF is fine",
                file_edit("CSV", "TSV", exclude=("PDF",)),
            ),
        ):
            with self.subTest(clause=clause):
                reply = self.planned(
                    f"{SUBJECT}; {clause}",
                    formats=proposed,
                    decisions={"format": decision(clause)},
                )
                self.assertEqual(
                    groups("CSV", "TSV"), reply["state"]["formats"]
                )
                self.assert_disclosed(reply, "PDF")

    def test_exception_inside_negation_preserves_the_allowed_format(self):
        clause = "不需要 PDF 以外的格式"
        for proposed, expected in (
            (file_edit("PDF"), groups("PDF")),
            (file_edit(exclude=("PDF",)), None),
        ):
            with self.subTest(proposed=proposed):
                reply = self.planned(
                    f"河口鹽度，{clause}",
                    topic="河口鹽度",
                    formats=proposed,
                    decisions={"format": decision(clause)},
                )
                self.assertEqual(expected, reply["state"]["formats"])
                if expected is None:
                    self.assert_disclosed(reply, "PDF")

    def test_partial_suffix_list_accounts_for_both_members(self):
        clause = "file extensions .xyz or .grid"
        reply = self.planned(
            f"{SUBJECT}; {clause}",
            extensions=file_edit("xyz"),
            decisions={"format": decision(clause)},
        )
        self.assertCountEqual(
            ["xyz", "grid"], reply["state"]["extensions"]["include"]
        )

    def test_written_range_accounts_for_both_endpoints(self):
        for text, start, end, expected in (
            ("from 2010 to 2015", "2010", None, ("2010", "2015")),
            ("between 2010 and 2015", None, "2015", ("2010", "2015")),
            ("from 2010 to 2015", "2010", "2010", None),
            ("2010 年到 2015 年", "2015", "2015", None),
            ("in 2015", None, "2015", ("2015", "2015")),
        ):
            with self.subTest(text=text, start=start, end=end):
                reply = self.planned(
                    f"{SUBJECT} {text}",
                    time={"start": start, "end": end},
                    decisions={"time": decision(text)},
                )
                if expected is None:
                    self.assertIsNone(reply["state"]["time"])
                    self.assert_disclosed(reply, "2010", "2015")
                else:
                    self.assert_period(reply, *expected)

    def test_grounded_time_keeps_the_other_endpoint_and_its_precision(self):
        state = {"topic": SUBJECT, "time": PRIOR_PERIOD}
        reply = self.planned(
            "use coverage in 2008 for estuary salinity",
            state,
            time={"start": "2008-01-01", "end": None},
            decisions={"time": decision("in 2008")},
        )
        self.assert_period(reply, "2008-01-01", "2022")

    def test_unwritten_year_and_comparison_preserve_committed_time(self):
        state = {"topic": SUBJECT, "time": PRIOR_PERIOD}
        reply = self.planned(
            "only CSV files please",
            state,
            time={"start": "2015", "end": None},
            decisions={"time": decision("only CSV files please")},
        )
        self.assert_period(reply, "2002", "2022")
        self.assert_disclosed(reply, "2015")
        reply = self.planned("compare with the previous year", state)
        self.assert_period(reply, "2002", "2022")
        self.assertEqual([], reply["notices"])

    def test_written_year_end_supplies_the_cutoff(self):
        text = "截至 2009 年底"
        reply = self.planned(
            f"{SUBJECT}，{text}",
            time={"start": None, "end": "2009"},
            decisions={"time": decision(text)},
        )
        self.assert_period(reply, None, "2009-12-31")

    def test_format_subject_and_independent_rejections(self):
        state = {"topic": SUBJECT, "formats": groups("CSV")}
        reply = self.planned(
            "actually, NetCDF tools", state, topic="NetCDF tools"
        )
        self.assertIn("NetCDF tools", reply["state"]["topic"])
        self.assertEqual(groups("CSV"), reply["state"]["formats"])
        for reason in ("off_topic", "unsafe", "none"):
            with self.subTest(reason=reason):
                reply = self.planned(
                    "Unrelated: NetCDF tools",
                    state,
                    action="reject",
                    reason=reason,
                    status="rejected",
                )
                self.assertEqual(SUBJECT, reply["state"]["topic"])

    def test_closed_withdrawals_keep_the_other_group(self):
        state = {"topic": SUBJECT, "formats": groups("ODS", exclude=("PDF",))}
        for text in (
            "undo the ODS filter",
            "forget about ODS",
            "撤掉 ODS",
            "取消 ODS",
        ):
            with self.subTest(text=text):
                reply = self.planned(
                    text,
                    state,
                    formats={"include": "clear", "exclude": "keep"},
                    decisions={"format": decision(text)},
                )
                self.assertEqual(
                    groups(exclude=("PDF",)), reply["state"]["formats"]
                )

    def test_file_polarity(self):
        for clause in (
            "with PDF left out",
            "anything other than PDF",
            "PDF not needed here",
            "any delivery format minus PDF",
            "PDF 檔先不用",
            "任何格式除了 PDF",
            "PDF 格式除外",
            "排除 PDF 格式即可",
            "PDF 文档先不用",
        ):
            for correct in (True, False):
                with self.subTest(clause=clause, correct=correct):
                    reply = self.planned(
                        f"{SUBJECT}; {clause}",
                        formats=file_edit(exclude=("PDF",))
                        if correct
                        else file_edit("PDF"),
                        decisions={"format": decision(clause, "clear")},
                    )
                    expected = groups(exclude=("PDF",)) if correct else None
                    self.assertEqual(expected, reply["state"]["formats"])
                    if correct:
                        self.assertNotIn("PDF", str(reply["notices"]))
                    else:
                        self.assert_disclosed(reply, "PDF")

    def test_negation_stays_on_its_own_list_member(self):
        for clause in (
            "use CSV, but not PDF",
            "CSV required, with PDF left out",
            "include CSV; PDF not needed",
            "CSV uploads only, other than PDF",
            "CSV 留著，PDF 先不用",
            "只收 CSV，但排除 PDF",
            "納入 CSV、不要 PDF",
            "用 CSV、PDF 格式除外",
            "仅收 CSV，PDF 文档不要",
        ):
            with self.subTest(clause=clause):
                reply = self.planned(
                    f"{SUBJECT}; {clause}",
                    formats=file_edit("CSV", exclude=("PDF",)),
                    decisions={"format": decision(clause, "clear")},
                )
                self.assertEqual(
                    groups("CSV", exclude=("PDF",)), reply["state"]["formats"]
                )
                self.assertNotIn("PDF", str(reply["notices"]))

    def test_written_names_ground_file_operands(self):
        for clause, value in (
            ("distributed as Jupyter notebooks", "IPYNB"),
            ("available in NetCDF", "NC"),
            ("portable network graphics downloads", "PNG"),
            ("network common data form files only", "NC"),
            ("檔案採用 Jupyter 筆記本", "IPYNB"),
            ("只提供 NetCDF 格式", "NC"),
            ("要用 Portable Network Graphics", "PNG"),
            ("可下載的資料用 Jupyter 筆記本", "IPYNB"),
            ("用 Jupyter 笔记本格式", "IPYNB"),
        ):
            for correct in (True, False):
                with self.subTest(clause=clause, correct=correct):
                    reply = self.planned(
                        f"{SUBJECT}; {clause}",
                        formats=file_edit(value if correct else "GIF"),
                        decisions={"format": decision(clause)},
                    )
                    self.assertEqual(
                        groups(value) if correct else None,
                        reply["state"]["formats"],
                    )
                    if not correct:
                        self.assert_disclosed(reply, value)

    def test_commit_preserves_replacement_and_withdrawal(self):
        state = {"topic": SUBJECT, "formats": groups("CSV", "TSV")}
        for clause, values in (
            ("trade CSV for ODS", ("ODS", "TSV")),
            ("CSV is to be replaced by ODS", ("ODS", "TSV")),
            ("please take CSV off our filter", ("TSV",)),
            ("CSV can come off the filter now", ("TSV",)),
            ("格式由 CSV 調為 ODS", ("ODS", "TSV")),
            ("把 CSV 那格調作 ODS", ("ODS", "TSV")),
            ("把 CSV 從格式條件拿掉", ("TSV",)),
            ("CSV 的篩選就撤回", ("TSV",)),
            ("CSV 的筛选条件撤回", ("TSV",)),
        ):
            for correct in (True, False):
                with self.subTest(clause=clause, correct=correct):
                    reply = self.planned(
                        clause,
                        state,
                        formats=file_edit(*(values if correct else ("GIF",))),
                        decisions={"format": decision(clause)},
                    )
                    self.assertEqual(
                        groups(*values) if correct else state["formats"],
                        reply["state"]["formats"],
                    )
                    if correct:
                        self.assertNotIn("CSV", str(reply["notices"]))
                    else:
                        self.assert_disclosed(reply, "CSV")

    def test_mixed_suffix_polarity(self):
        state = {
            "topic": SUBJECT,
            "time": PRIOR_PERIOD,
            "formats": groups("CSV"),
        }
        for clause in (
            "with .xyz left out",
            "anything other than .xyz suffixes",
            ".xyz files are not needed",
            "all suffixes minus .xyz",
            "副檔名 .xyz 先不用",
            "副檔名 .xyz 請省略，.xyz 除外",
            "任何副檔名除了 .xyz",
            ".xyz 檔案排除即可",
            "副档名 .xyz 先不用",
        ):
            for correct in (True, False):
                with self.subTest(clause=clause, correct=correct):
                    query = f"coverage 2007 through 2014; {clause}"
                    reply = self.planned(
                        query,
                        state,
                        time={"start": "2007", "end": "2014"},
                        extensions=file_edit(exclude=("xyz",))
                        if correct
                        else file_edit("xyz"),
                        decisions={
                            "format": decision(clause),
                            "time": decision("2007 through 2014"),
                        },
                    )
                    self.assert_period(reply, "2007", "2014")
                    self.assertEqual(
                        state["formats"], reply["state"]["formats"]
                    )
                    self.assertEqual(
                        groups(exclude=("xyz",)) if correct else None,
                        reply["state"]["extensions"],
                    )
                    if not correct:
                        self.assert_disclosed(reply, ".xyz")

    def test_one_endpoint(self):
        state = {"topic": SUBJECT, "time": PRIOR_PERIOD}
        for clause, start, end in (
            ("shift the lower bound to 2009", "2009", "2022"),
            ("update the start date to 2009", "2009", "2022"),
            ("push the upper boundary to 2009", "2002", "2009"),
            ("extend the end to 2009", "2002", "2009"),
            ("起點移到 2009 年", "2009", "2022"),
            ("將下限設為 2009 年", "2009", "2022"),
            ("把終點挪到 2009 年", "2002", "2009"),
            ("請把上限改為 2009 年", "2002", "2009"),
            ("结束时间调整到 2009 年", "2002", "2009"),
        ):
            self._time_pair(clause, state, start, end)

    def test_open_bounds(self):
        state = {"topic": SUBJECT, "time": PRIOR_PERIOD}
        for clause, start, end in (
            ("stop at no later than 2009", None, "2009"),
            ("coverage up to 2009", None, "2009"),
            ("include 2009 and later", "2009", None),
            ("coverage 2009 onward", "2009", None),
            ("涵蓋到 2009 年以前", None, "2009"),
            ("以截至 2009 年為止的資料為主", None, "2009"),
            ("年份 2009 年起", "2009", None),
            ("僅採 2009 年以後", "2009", None),
            ("覆盖期 2009 年以后", "2009", None),
        ):
            self._time_pair(clause, state, start, end)

    def _time_pair(self, clause, state, start, end):
        for correct in (True, False):
            with self.subTest(clause=clause, correct=correct):
                reply = self.planned(
                    clause,
                    state,
                    time={"start": start, "end": end}
                    if correct
                    else {"start": "2009", "end": "2009"},
                    decisions={"time": decision(clause)},
                )
                if correct:
                    self.assert_period(reply, start, end)
                    self.assertNotIn("2009", str(reply["notices"]))
                else:
                    self.assert_period(reply, "2002", "2022")
                    self.assert_disclosed(reply, "2009")

    def test_relative_calendar_year(self):
        state = {"topic": SUBJECT, "time": PRIOR_PERIOD}
        for clause, phrase, offset in (
            (
                "coverage in the previous calendar year",
                "previous calendar year",
                -1,
            ),
            ("restrict it to four years ago", "four years ago", -4),
            ("counts from this calendar year", "this calendar year", 0),
            ("only during the previous year", "previous year", -1),
            ("改看四年前的觀測", "四年前", -4),
            ("涵蓋去年整年", "去年", -1),
            ("上一個年度的觀測就行", "上一個年度", -1),
            ("用前一年度資料", "前一年度", -1),
            ("坚持上一个年度", "上一个年度", -1),
        ):
            for correct in (True, False):
                with self.subTest(clause=clause, correct=correct):
                    year = 2026 + offset
                    reply = self.planned(
                        clause,
                        state,
                        time={
                            "kind": "relative",
                            "mode": "calendar",
                            "unit": "year",
                            "value": offset,
                            "text": phrase,
                        }
                        if correct
                        else "clear",
                        decisions={"time": decision(clause)},
                    )
                    self.assert_period(reply, f"{year}-01-01", f"{year}-12-31")
                    self.assertNotIn(phrase, str(reply["notices"]))

    def test_negated_coverage(self):
        state = {"topic": SUBJECT, "time": PRIOR_PERIOD}
        for clause in (
            "skip the interval 2005 through 2009",
            "coverage from 2005 to 2009 omitted",
            "leave out coverage from 2005 to 2009",
            "except spans between 2005 and 2009",
            "minus the span 2005 through 2009",
            "涵蓋期間避開 2005 至 2009 年",
            "2005 至 2009 年除外",
            "請剔除 2005 到 2009 年",
            "略過 2005 至 2009 年的觀測",
            "跳过 2005 到 2009 年的观测",
        ):
            for correct in (True, False):
                with self.subTest(clause=clause, correct=correct):
                    reply = self.planned(
                        clause,
                        state,
                        time="keep"
                        if correct
                        else {"start": "2005", "end": "2009"},
                        decisions={"time": decision(clause)},
                        negated_time=correct and clause.startswith("minus"),
                    )
                    self.assert_period(reply, "2002", "2022")
                    self.assert_disclosed(reply, "2009")
                    self.assertEqual(1, str(reply["notices"]).count("2005"))
                    self.assertNotIn("negated_time", reply["plan"])

    def test_reversed_and_abbreviated_ranges(self):
        state = {"topic": SUBJECT, "time": PRIOR_PERIOD}
        for clause in (
            "use the period 2016 through 2007",
            "keep dates between 2016 and 2007",
            "search the window 2016 to 2007 instead",
            "use coverage dates from 2016 to 2007",
            "期間請換為 2016 至 2007 年",
            "查 2016 到 2007 年的觀測",
            "把日期範圍改作 2016 年到 2007 年",
            "涵蓋 2016 年至 2007 年即可",
            "覆盖范围限于 2016 至 2007 年",
        ):
            for correct in (True, False):
                with self.subTest(clause=clause, correct=correct):
                    self.use_model_output(
                        action="refine",
                        topic=None,
                        time={"start": "2007", "end": "2016"}
                        if correct
                        else "keep",
                        decisions={"time": decision(clause)},
                    )
                    reply = self.send(query=clause, state=state).json()
                    self.assertEqual("ok", reply["status"], reply)
                    self.assert_period(reply, "2007", "2016")
                    self.assert_disclosed(reply, "2007", "2016")

    def test_compact_range_beside_file_withdrawal(self):
        for query, quote in (
            ("estuary salinity, coverage 2005-09", "2005-09"),
            ("estuary salinity, use 2005-09 and drop CSV", "2005-09"),
            ("estuary salinity, drop CSV and use 2005-09", "2005-09"),
            ("estuary salinity, years 2005-09; withdraw CSV", "2005-09"),
            ("河口鹽度，CSV 不用，涵蓋 2005-09", "2005-09"),
            ("河口鹽度，涵蓋 2005-09，撤回 CSV", "2005-09"),
            ("河口鹽度，期間 2005-09，格式不用 CSV", "2005-09"),
            ("河口鹽度，只看 2005-09、取消 CSV", "2005-09"),
            ("河口盐度，覆盖 2005-09，移除 CSV", "2005-09"),
        ):
            with self.subTest(query=query):
                reply = self.planned(
                    query,
                    topic=SUBJECT if query.startswith(SUBJECT) else query[:4],
                    time={"start": "2005", "end": "2009"},
                    decisions={"time": decision(quote)},
                )
                self.assert_period(reply, "2005", "2009")
                self.assertNotIn("2005", str(reply["notices"]))

    def test_a_format_word_can_be_part_of_a_subject(self):
        for topic in (
            "CSV parsing error survey",
            "PDF accessibility barriers",
            "JSON transformation benchmarks",
            "CSV 剖析錯誤統計",
            "PDF 無障礙評估",
            "JSON 格式转译研究",
        ):
            for correct in (True, False):
                with self.subTest(topic=topic, correct=correct):
                    name = topic.split()[0]
                    reply = self.planned(
                        f"Find research on {topic}",
                        topic=topic,
                        formats="keep" if correct else file_edit(name),
                    )
                    self.assertEqual(topic, reply["state"]["topic"])
                    self.assertIsNone(reply["state"]["formats"])

    def test_format_is_not_a_topic(self):
        for query, topic in (
            ("Topic doesn't matter; NetCDF for download", "NetCDF"),
            (
                "Any subject is fine, browse Jupyter notebooks",
                "Jupyter notebooks",
            ),
            ("No specific topic, only NetCDF files", "NetCDF files"),
            ("I have no subject in mind, only NetCDF", "keep"),
            ("主題都可以，下載 NetCDF 格式", "NetCDF"),
            ("沒有指定主題，只想看 NetCDF", "NetCDF"),
            ("題材不拘，只要 Jupyter 筆記本", "Jupyter 筆記本"),
            ("不限主題，NetCDF 檔案", "keep"),
            ("不限主题，只有 Jupyter 笔记本格式", "Jupyter 笔记本格式"),
        ):
            for correct in (True, False):
                with self.subTest(query=query, correct=correct):
                    name = "IPYNB" if "Jupyter" in query else "NC"
                    # The deterministic browse route can consume a complete
                    # filter-only request before the model runs.
                    self.use_model_output(
                        topic=None if correct else topic,
                        formats=file_edit(name),
                    )
                    reply = self.send(query=query).json()
                    self.assertEqual("ok", reply["status"], reply)
                    self.assertTrue(reply["state"]["browse"])
                    self.assertEqual("", reply["state"]["topic"])
                    self.assertEqual(groups(name), reply["state"]["formats"])

    def test_explicit_switch_preserves_new_region(self):
        self.enterContext(
            patch.object(RetrievalEngine, "supports_place", True)
        )
        state = {
            "topic": SUBJECT,
            "time": PRIOR_PERIOD,
            "formats": groups("CSV"),
        }
        for query, topic in (
            ("Unrelated: oyster ponds in eastern Taiwan", "oyster ponds"),
            (
                "Separate search: oyster ponds in eastern Taiwan",
                "oyster ponds",
            ),
            (
                "A different topic: oyster ponds in eastern Taiwan",
                "oyster ponds",
            ),
            ("Switch to oyster ponds in eastern Taiwan", "oyster ponds"),
            ("另外查東部的蚵田", "蚵田"),
            ("另查東部牡蠣養殖", "牡蠣養殖"),
            ("改查東部的牡蠣池", "牡蠣池"),
            ("換成搜尋東部蚵田分布", "蚵田分布"),
            ("另外查东部的牡蛎池", "牡蛎池"),
        ):
            for correct in (True, False):
                with self.subTest(query=query, correct=correct):
                    reply = self.planned(
                        query,
                        state,
                        action="new_search" if correct else "clarify",
                        topic=topic if correct else None,
                        reason="none" if correct else "unsupported_condition",
                    )
                    result = reply["state"]
                    self.assertIn(topic, result["topic"])
                    self.assertNotIn(SUBJECT, result["topic"])
                    self.assertIsNone(result["formats"])
                    self.assertIsNone(result["time"])
                    if not result.get("place"):
                        self.assertTrue(
                            any(
                                label in str(reply["notices"])
                                for label in ("東部", "东部", "eastern")
                            ),
                            reply,
                        )

    def test_condition_row_and_planner_agree(self):
        state = {"topic": SUBJECT, "formats": groups("CSV", "TSV")}
        for query, values in (
            ("trade CSV for ODS", ["ODS", "TSV"]),
            ("CSV needs to come off the filter", ["TSV"]),
        ):
            formats = file_edit(*values)
            edit = {
                "op": "update",
                "value": {
                    "group": "formats_include",
                    "mode": "any",
                    "values": values,
                },
            }
            with self.subTest(query=query):
                planned = self.planned(
                    query,
                    state,
                    formats=formats,
                    decisions={"format": decision(query)},
                )
                edited = self._row_edit(state, edit)
                self.assertEqual(edited, planned["state"])
                repeated = self.planned(
                    query,
                    edited,
                    formats=formats,
                    decisions={"format": decision(query)},
                )
                self.assertEqual(edited, repeated["state"])

    def test_withdrawing_the_last_required_member_matches_remove(self):
        state = {"topic": SUBJECT, "formats": groups("CSV", exclude=("ZIP",))}
        query = "CSV format can come off the filter"
        planned = self.planned(
            query,
            state,
            formats={"include": "clear", "exclude": "keep"},
            decisions={"format": decision(query)},
        )
        row = self._row_edit(
            state, {"op": "remove", "group": "formats_include"}
        )
        self.assertEqual(row, planned["state"])

    def _row_edit(self, state, edit):
        from search.tests.fixtures import KEY

        response = self.client.post(
            "/v1/turn",
            headers={"Authorization": "Bearer " + KEY},
            json={"state": state, "edit": edit},
        )
        self.assertEqual(200, response.status_code, response.text)
        return response.json()["state"]


def test_structured_omitted_condition_labels():
    from search.api.conversation.notices import omission_labels

    wording = [
        "排除 PNG",
        "撤回格式 ODS",
        "排除 .xyz",
        "撤回副檔名 .grid",
        "排除 2016 年以前",
        "排除 2016 年起",
        "設定涵蓋期間終點為 2016",
        "排除 2007～2016 年",
        "衝突的檔案格式",
        "衝突的副檔名",
    ]
    keys = [
        "exclude_format PNG",
        "remove_included_format ODS",
        "exclude_extension .xyz",
        "remove_included_extension .grid",
        "excluded_period_before 2016",
        "excluded_period_after 2016",
        "set_coverage_end 2016",
        "excluded_period 2007 2016",
        "conflicting_format",
        "conflicting_extension",
    ]
    assert list(omission_labels(wording)) == [
        {"kind": "category", "value": key} for key in keys
    ]
