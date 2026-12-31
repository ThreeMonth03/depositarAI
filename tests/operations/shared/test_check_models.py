"""Test models that a stand-in plays, over real HTTP."""

import io
import json
import os
import re
import shutil
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import call, patch

import pytest

from depositarai.api.conversation.overview.evidence import dataset_input
from depositarai.operations.shared import check_models
from depositarai.operations.shared.paths import repository_root
from tests.api.shared.test_model_service import (
    SECRET,
    Answer,
    Service,
    ServiceCase,
    completion,
    refusal,
)
from tests.support.dataset_fixtures import (
    condition_document,
    planner_reply,
    result,
)

# What a good model makes of the questions that ask for data.
SITE_FLOW = repository_root() / "tests/fixtures/site_flow"
TOPICS = {
    "路燈": "路燈用電量",
    "紫斑蝶": "紫斑蝶數量",
    "海龜": "海龜目擊",
    "railway": "railway noise",
    "fireflies": "firefly habitats",
    "rain": "rain",
}
OFF_TOPIC = {
    "颱風": "颱風夜",
    "火鍋": "火鍋",
    "photos": "holiday photos",
    "football": "football world cup",
}
SUMMARY = "contains hourly noise levels at stations beside railway lines"


# The first field of each form that is in this list says who answers it.
KINDS = "decision", "asks_for", "kind", "datasets", "topic", "status"


class Model(Service):
    """Answer like a good model. A test replaces the answers of one kind."""

    def __init__(self, case):
        super().__init__(case)
        self.other = {}

    def reply_to(self, body):
        text = body["messages"][-1]["content"]
        schema = body["response_format"]["json_schema"]["schema"]
        schema = schema["properties"].get("reply", schema)
        fields = schema.get("anyOf", [schema])[0]["properties"]
        kind = next(
            kind
            for kind in KINDS
            if any(name.startswith(kind) for name in fields)
        )
        if other := self.other.get(kind):
            wanted = callable(other)
            answer = other(text, schema) if wanted else other.pop(0)
            if answer:
                return answer
        return getattr(self, kind)(text, schema)

    def decision(self, text, _schema):
        return said({"decision": "search" if topic(text) else "out_of_scope"})

    def asks_for(self, text, _schema):
        return said({"asks_for": "data" if topic(text) else "nothing"})

    def kind(self, text, schema, **plan):
        asked = {"reply_schema": schema, "message": text}
        plan = {"kind": "new_search", "topic": topic(text), **plan}
        text = planner_reply(asked, plan)["reply"]
        if "anyOf" in schema:
            return said({"reply": json.loads(text)})
        return completion(text)

    def topic(self, text, _schema):
        if text.isascii():
            return said({"topic_zh": "鐵路噪音"})
        return said({"topic_en": ["street lights"]})

    def status(self, _text, schema):
        if "citations" in schema["properties"]:
            said_file = {"resource": 1, "fields": ["name"]}
            reply = {"status": "answer", "order": "latest", "dataset": []}
            return said(reply | {"citations": [said_file]})
        return said({"status": "found", "passages": [1]})

    def datasets(self, text, _schema):
        contains = (
            "記錄各里路燈每個月的用電度數" if "路燈" in text else SUMMARY
        )
        entry = {"source": 1, "contains": contains, "match": "yes"}
        return said({"datasets": [entry]})


def said(value):
    return completion(json.dumps(value, ensure_ascii=False))


def topic(text, topics=TOPICS):
    return next((topics[word] for word in topics if word in text), None)


def test_the_question_model_is_counted_for_itself(monkeypatch):
    monkeypatch.setenv("SEARCH_API_QUESTION_API", "openai")
    assert check_models._role("conversation_plan") == "question model"
    assert check_models._role("conversation_translate") == "answer model"


class CheckTests(ServiceCase):
    stand_in = Model

    def check(self, *arguments):
        shown = io.StringIO()
        with redirect_stdout(shown), redirect_stderr(shown):
            code = check_models.main(arguments)
        self.assertNotIn(SECRET, shown.getvalue())
        return code, shown.getvalue()

    def test_good_models_can_open_the_site(self):
        code, shown = self.check()
        self.assertEqual(8, shown.count("   Right"), shown)
        self.assertIn("Good enough to open the site. 8 of 8", shown)
        self.assertEqual(0, code)
        # The operator plans the quota with these numbers.
        calls = re.findall(r"([0-9]) to the", shown)
        self.assertEqual(len(self.service.requests), sum(map(int, calls)))
        # The stand-in reports 900 tokens read and 700 written for each call.
        self.assertIn("4 to the answer model", shown)
        self.assertIn("read 3600 tokens and wrote 2800", shown)

    def test_a_model_that_lets_everything_in_is_not_good_enough(self):
        self.service.other = {
            "decision": lambda *_: said({"decision": "search"}),
            "asks_for": lambda *_: said({"asks_for": "data"}),
            "kind": lambda *asked: self.service.kind(
                *asked, topic=topic(asked[0], TOPICS | OFF_TOPIC)
            ),
        }
        code, shown = self.check()
        self.assertEqual(
            4, shown.count("Wrong: searched, although it asks for no data")
        )
        self.assertIn(
            "Subject check: 8 of 8 messages judged, 0 refused by mistake, "
            "4 let through by mistake.",
            shown,
        )
        self.assertIn("Not good enough to open the site. 4 of 8", shown)
        self.assertEqual(1, code)

    def test_each_way_to_be_wrong_has_its_words(self):
        refused = {
            "decision": lambda *_: said({"decision": "out_of_scope"}),
            "asks_for": lambda *_: said({"asks_for": "nothing"}),
        }
        plan = self.service.kind
        no_match = {"source": 1, "contains": "記錄用電度數", "match": "no"}
        # A text in the wrong language is not shown.
        no_text = {"source": 1, "contains": "power use", "match": "yes"}
        # The site would show this, because it checks only numbers and names.
        invented = {"source": 1, "contains": "收錄香蕉食譜", "match": "yes"}
        summary = "the summary says nothing that the dataset supports"
        silent = "no usable reply from the "
        for other, words in (
            (refused, "refused, although it asks for data"),
            (
                {"kind": lambda *asked: plan(*asked, topic="用電量")},
                "the subject got lost",
            ),
            (
                {"kind": lambda *asked: plan(*asked, roles={"2": "unsure"})},
                "the filter for formats is wrong",
            ),
            ({"datasets": lambda *_: said({"datasets": [no_match]})}, summary),
            ({"datasets": lambda *_: said({"datasets": [no_text]})}, summary),
            ({"datasets": lambda *_: said({"datasets": [invented]})}, summary),
            (
                {"kind": lambda *_: completion("Sorry")},
                silent + "answer model",
            ),
            ({"topic": lambda *_: refusal(500)}, silent + "answer model"),
            ({"decision": lambda *_: refusal(500)}, silent + "subject check"),
        ):
            with self.subTest(words=words):
                self.service.other = other
                code, shown = self.check("--question", "1")
                self.assertIn("   Wrong: " + words, shown)
                self.assertIn("Not good enough to open the site.", shown)
                self.assertEqual(1, code)

    def test_the_answer_model_can_check_alone(self):
        with patch.dict(os.environ, SEARCH_API_SCOPE_USE="answer"):
            code, shown = self.check()
            self.assertEqual((0, 8), (code, shown.count("   Right")), shown)
            self.assertNotIn("to the subject check", shown)
            self.assertIn("4 to the answer model", shown)
            self.assertIn(
                "Subject check by the answer model: 8 of 8 messages judged, "
                "0 refused by mistake, 0 let through by mistake.",
                shown,
            )
            self.service.other = {
                "asks_for": [
                    said({"asks_for": "nothing"}),
                    refusal(500),
                    said({"asks_for": "data"}),
                ],
                "kind": lambda *asked: self.service.kind(
                    *asked, topic=topic(asked[0], TOPICS | OFF_TOPIC)
                ),
            }
            code, shown = self.check()
        self.assertEqual(1, code)
        self.assertIn(
            "7 of 8 messages judged, 1 refused by mistake, "
            "1 let through by mistake.",
            shown,
        )

    def test_the_check_gets_no_blame_for_the_faults_of_others(self):
        plan = self.service.kind
        for other, words in (
            (
                {"datasets": lambda *_: refusal(500)},
                "Wrong: no usable reply from the answer model",
            ),
            (
                {"kind": lambda *asked: plan(*asked, kind="unsafe")},
                "Wrong: refused, although it asks for data",
            ),
            # The answer model overrules this refusal.
            (
                {"decision": lambda *_: said({"decision": "out_of_scope"})},
                "Right",
            ),
        ):
            for use in ("", "answer"):
                with (
                    self.subTest(words=words, use=use),
                    patch.dict(os.environ, SEARCH_API_SCOPE_USE=use),
                ):
                    self.service.other = other
                    _, shown = self.check("--question", "1")
                    self.assertIn("   " + words, shown)
                    self.assertIn(
                        ": 1 of 1 messages judged, 0 refused by mistake, "
                        "0 let through by mistake.",
                        shown,
                    )

    def test_a_summary_from_another_service_is_counted_for_itself(self):
        other = Model(self)
        with patch.dict(os.environ, other.settings("summary")):
            code, shown = self.check("--question", "1")
            self.assertEqual(0, code, shown)
            self.assertEqual(4, len(self.service.requests))
            self.assertEqual(1, len(other.requests))
            self.assertIn("3 to the answer model", shown)
            self.assertIn("1 to the summary model", shown)
            self.assertIn("answer model read 2700 tokens and wrote", shown)
            self.assertIn("summary model read 900 tokens and wrote", shown)
            other.other = {"datasets": lambda *_: refusal(500)}
            _, shown = self.check("--question", "1")
        self.assertIn("no usable reply from the summary model", shown)

    def test_a_service_can_report_no_tokens(self):
        def without_usage(text, schema):
            reply = json.loads(self.service.datasets(text, schema).body)
            del reply["usage"]
            return Answer(body=json.dumps(reply).encode())

        silent = {"datasets": without_usage}
        self.service.other = silent
        _, shown = self.check("--question", "1")
        self.assertIn(
            "the answer model read 2700 tokens and wrote 2100 in the calls "
            "that reported them",
            shown,
        )
        other = Model(self)
        self.service.other, other.other = {}, silent
        with patch.dict(os.environ, other.settings("summary")):
            code, shown = self.check("--question", "1")
        self.assertIn("answer model read 2700 tokens and wrote 2100;", shown)
        self.assertIn("the summary model reported no tokens\n", shown)
        self.assertEqual(0, code)

    def test_a_summary_can_use_its_own_words(self):
        for number, contains in (
            ("1", "有每盞路燈的耗電"),
            ("1", "記錄逐月的耗電與燈具"),
            ("5", "contains sound in dB for forty places"),
            ("5", "covers measurements at stations near the rails"),
        ):
            entry = {"source": 1, "contains": contains, "match": "partly"}
            self.service.other = {"datasets": [said({"datasets": [entry]})]}
            with self.subTest(contains=contains):
                code, shown = self.check("--question", number)
                self.assertEqual(0, code, shown)

    def test_a_fact_is_not_in_the_question(self):
        """A model that only repeats the question must not pass."""
        for question in check_models.QUESTIONS:
            if question.dataset:
                self.assertNotRegex(question.text, question.fact)

    def test_the_program_explains_a_refusal_once(self):
        self.service.other = dict.fromkeys(
            ("asks_for", "kind"), lambda *_: refusal(401)
        )
        shown = subprocess.run(
            [sys.executable, "-m", check_models.__name__],
            capture_output=True,
            check=False,
            cwd=repository_root() / "src",
            encoding="utf-8",
            timeout=60,
        )
        self.assertEqual(1, shown.returncode, shown.stderr)
        self.assertEqual(
            "   Why: answer model: the service refused the key (HTTP 401)\n",
            shown.stderr,
        )
        self.assertIn("Not good enough to open the site. 0 of 8", shown.stdout)

    def test_one_question_saves_quota(self):
        """The plan is asked for twice at most, so six calls are the most."""
        cut = completion('{"kind"', "length")
        for unreadable, most in ((0, 5), (1, 6)):
            self.service.requests.clear()
            self.service.other = {"kind": [cut] * unreadable}
            code, shown = self.check("--question", "1")
            self.assertIn("1 of 1 questions are right. Ask all", shown)
            self.assertEqual((0, most), (code, len(self.service.requests)))

    def test_nobody_asks_before_the_service_says_so(self):
        """Some services also count the requests that they refuse."""
        asked = []

        def refuse(text, _schema):
            asked.append(text)
            return refusal(429, Retry_After="60")

        self.service.other = {"decision": refuse}
        code, shown = self.check()
        self.assertIn("0 of 8 questions are right", shown)
        self.assertEqual((1, 1), (code, len(asked)))

    def test_the_pause_is_between_two_questions(self):
        with patch.object(check_models, "time") as clock:
            clock.monotonic.return_value = 0
            self.check("--pause", "60")
        self.assertEqual([call(60)] * 7, clock.sleep.call_args_list)

    def test_the_summary_gets_the_fields_of_a_real_dataset(self):
        fields = dataset_input(1, result(1, 1.0), condition_document())
        for question in check_models.QUESTIONS:
            if question.dataset:
                self.assertEqual(fields.keys(), question.dataset.keys())


def test_the_check_uses_its_empty_catalog_for_suggestions(monkeypatch):
    def unexpected():
        pytest.fail("the check tried to read the site's catalog settings")

    monkeypatch.setattr(
        "depositarai.api.shared.config.Settings.from_environment", unexpected
    )
    models = check_models.Models()
    extensions = check_models.extensions_from_environment()
    engine = check_models.engine_without_catalog(models, extensions)
    assert engine.backend is models
    assert engine.settings is check_models._SITE
    reply = models.dispatch(
        "filter_suggestions",
        {
            "topic": "路燈",
            "translation": None,
            "shown": [],
            "conditions": {"formats": {"include": ["CSV"]}},
            "withdrawn": [],
        },
    )
    assert reply == {
        "manifest_sha256": check_models.NO_CATALOG,
        "suggestions": [],
    }
    assert not models.asked


def test_the_checker_counts_the_site_judge(tmp_path, monkeypatch, capsys):
    import sys

    from tests.support.dataset_fixtures import ConversationFixture

    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setenv(
        "SEARCH_API_EXTENSIONS_FILE", str(tmp_path / "extensions.json")
    )
    (tmp_path / "extensions.json").write_text("{}")
    shutil.copy(SITE_FLOW / "judge.py", tmp_path)
    from depositarai.api.conversation.agents.load import DEFAULT

    (tmp_path / "flow.yaml").write_text(
        DEFAULT.read_text()
        .replace(
            "depositarai.api.conversation.message.JudgeMessage", "judge.Refuse"
        )
        .replace("      agents: agents\n", "")
        .replace("judged: plan", "judged: agents")
    )

    class Models(ConversationFixture):
        def __init__(self):
            super().__init__()
            self.silent = set()
            self.asked = {}

    monkeypatch.setattr(check_models, "Models", Models)
    try:
        check_models.check([1])
        assert (
            "1 of 1 messages judged, 1 refused by mistake"
            in capsys.readouterr().out
        )
    finally:
        sys.modules.pop("judge", None)


def test_checker_runs_a_model_free_summary(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setenv(
        "SEARCH_API_EXTENSIONS_FILE", str(tmp_path / "extensions.json")
    )
    (tmp_path / "extensions.json").write_text("{}")
    (tmp_path / "flow.yaml").write_text("""
summary:
  - id: skip
    class: no_summary.Skip
    next: {reply: end}
""")
    shutil.copy(SITE_FLOW / "no_summary.py", tmp_path)
    models = check_models.Models()
    question = check_models.QUESTIONS[0]
    from depositarai.api.conversation.overview import ask

    monkeypatch.setattr(
        ask, "ModelTransport", lambda *a, **kw: pytest.fail("model call")
    )
    try:
        models.dispatch(
            "conversation_overview",
            {
                "question": question.text,
                "dataset": question.dataset,
                "fact": question.fact,
            },
        )
        assert sys.modules["no_summary"].seen == [
            question.text.replace("，", ",")
        ]
        assert not models.asked
    finally:
        sys.modules.pop("no_summary", None)
