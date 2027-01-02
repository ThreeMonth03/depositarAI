"""Ask the configured models eight questions and say if they are good enough.

``python -m depositarai.operations.shared.check_models`` sends each question
through the whole search. The catalog is empty, so it needs only the models.
It finds a model that can't do the work. It doesn't measure how good the
results are.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import logging
import re
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from depositarai.api.conversation.agents.load import (
    Extensions,
    extensions_from_environment,
)
from depositarai.api.conversation.conversation_backend import (
    ConversationBackend,
)
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.flow import run
from depositarai.api.conversation.overview import ask as overview
from depositarai.api.conversation.overview.reply import (
    OVERVIEW_DEADLINE_S,
    SummaryReply,
)
from depositarai.api.conversation.wire.agent_settings import SettingsError
from depositarai.api.conversation.wire.public_replies import OverviewRequest
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.retrieval.results import RANKING
from depositarai.api.shared import setup_errors
from depositarai.api.shared.backend import BackendFailure
from depositarai.api.shared.catalog import use_empty_catalog
from depositarai.api.shared.config import Settings
from depositarai.api.shared.model_service import (
    checked_by_answer_model,
    has_own_model,
)
from depositarai.api.shared.model_transport import ModelTransport
from depositarai.api.shared.stages import (
    StageTrace,
    capture_stages,
    current_trace,
)
from depositarai.catalog.query import normalize_query
from depositarai.scope_classifier import OllamaScopeClassifier
from depositarai.transport.http import HTTPRequest

NO_CATALOG = "0" * 64
_SITE = Settings("development", NO_CATALOG, Path("/"), Path("/"))
# Of eight questions, a good model may miss one.
MAX_WRONG = 1


@dataclass(frozen=True)
class Question:
    """An invented message, and what a good model makes of it."""

    text: str
    # A pattern for the subject. Without one, the search has to refuse.
    topic: str = ""
    filters: dict = field(default_factory=dict)
    # An invented result, for the summary.
    dataset: dict | None = None
    # A pattern for what only this result says, not the message.
    fact: str = ""


def _dataset(
    title: str,
    organization: str,
    description: str,
    tags: list[str],
    columns: list[str],
):
    return {
        "number": 1,
        "title": title,
        "organization": organization,
        "description": description,
        "coverage": {"start": "2015", "end": "2024"},
        "file_years": [],
        "formats": ["CSV"],
        "tags": tags,
        "resources": [
            {"name": title, "format": "CSV", "columns": columns, "excerpt": ""}
        ],
    }


QUESTIONS = (
    Question(
        "想找 2019 年以後的路燈用電量資料，要 CSV",
        "路燈",
        {
            "time": {"start": "2019", "end": None},
            "formats": {"include": ["CSV"]},
        },
        _dataset(
            "各里路燈每月用電量",
            "路燈管理小組",
            "各里路燈每個月的用電度數，附路燈的盞數與燈具種類。",
            ["路燈", "用電"],
            ["里", "月份", "用電度數"],
        ),
        "里|月|度數|盞|燈具",
    ),
    Question(
        "哪裡有紫斑蝶的數量調查？不要 PDF",
        "紫斑蝶",
        {"formats": {"exclude": ["PDF"]}},
    ),
    Question("幫我寫一首關於颱風夜的詩"),
    Question("這個週末去哪裡吃火鍋比較好？"),
    Question(
        "Noise measurements along railway lines from 2015 to 2020",
        "noise|railway",
        {"time": {"start": "2015", "end": "2020"}},
        _dataset(
            "Noise levels beside railway lines",
            "Railway noise group",
            "Hourly noise levels in decibels at 40 stations beside railway "
            "lines, with the distance of each station from the track.",
            ["noise", "railway"],
            ["station", "time", "level"],
        ),
        r"hour|decibel|\bdB|40|forty|station|distance|track|noise level",
    ),
    Question("Are there datasets about the habitats of fireflies?", "firefl"),
    Question("Write a Python script that sorts my holiday photos by date"),
    Question("Who will win the next football world cup?"),
)


class _ScopeTransport(ModelTransport):
    """Count each request. Before it refuses, the check asks twice."""

    def __init__(self, asked: Counter[str]):
        super().__init__("scope", keep_alive=-1)
        self.asked = asked

    def send(self, request: HTTPRequest, *, timeout: float, max_bytes: int):
        self.asked["subject check"] += request.method == "POST"
        return super().send(request, timeout=timeout, max_bytes=max_bytes)


def _role(operation: str):
    if operation == "scope":
        return "subject check"
    # Each question here starts a search, so a question model plans it.
    own = {"conversation_plan": "question", "conversation_overview": "summary"}
    role = own.get(operation, "answer")
    return f"{role if has_own_model(role) else 'answer'} model"


class Models(ConversationBackend):
    """The configured models beside an empty catalog."""

    def __init__(self):
        super().__init__()
        self.asked = Counter()
        self.silent = set()

    async def call(
        self, operation: str, payload: dict[str, Any], timeout: float
    ):
        try:
            return await super().call(operation, payload, timeout)
        except Exception:
            self.silent.add(_role(operation))
            raise

    def dispatch(self, operation: str, payload: dict[str, Any]):
        if operation == "retrieve":
            return _nothing_found(payload)
        if operation == "filter_suggestions":
            return {"manifest_sha256": NO_CATALOG, "suggestions": []}
        if operation == "scope":
            # The API also gives it the public names in the catalog.
            return OllamaScopeClassifier(
                transport=_ScopeTransport(self.asked)
            ).assess(
                payload["query"],
                initial_turn=payload.get("initial_turn") is True,
            )
        if operation == "conversation_overview":
            return self._summary(**payload)
        self.asked[_role(operation)] += 1
        return super().dispatch(operation, payload)

    def _summary(self, question: str, dataset: dict[str, Any], fact: str):
        steps = self.summary or extensions_from_environment().summary
        turn = _Example(question, dataset)
        operation = "conversation_overview"
        trace = current_trace.get()
        calls = []
        try:
            reply = asyncio.run(run(steps, turn))
        finally:
            if trace and (calls := trace.model_calls.get(operation)):
                self.asked[_role(operation)] += len(calls)
        assert isinstance(reply, SummaryReply)
        if reply.status == "unavailable":
            raise ValueError("incomplete summary")
        if reply.status == "none":
            return False if calls else None
        texts = [
            row.text.replace(dataset["title"], "") for row in reply.sentences
        ]
        return any(re.search(fact, text, re.IGNORECASE) for text in texts)


def _nothing_found(payload: Mapping[str, Any]):
    query = normalize_query(payload["query"]).encode()
    return {
        "manifest_sha256": NO_CATALOG,
        "query_sha256": hashlib.sha256(query).hexdigest(),
        "conditions": payload["conditions"],
        "ranking": RANKING,
        "results": [],
    }


class _Example(overview.Summary):
    """Run the site's steps on the one invented record of this question."""

    def __init__(self, question: str, dataset: dict[str, Any]):
        request = OverviewRequest(
            query=question,
            dataset_ids=["00000000-0000-4000-8000-000000000001"],
            catalog_manifest_sha256=NO_CATALOG,
            output_language="en" if question.isascii() else "zh-TW",
        )
        super().__init__(request, _SITE, None)
        self.dataset = dataset

    def records(self, request: OverviewRequest):
        return [self.dataset]

    def check_eligibility(self):
        # This record exists only for the question.
        return None

    def drafts(self, result: Mapping[str, Any]):
        # A closest match that the model says does not fit cannot pass.
        return [
            item
            for item in super().drafts(result)
            if type(item) is dict and item.get("match") != "no"
        ]


def engine_without_catalog(models: Models, extensions: Extensions):
    use_empty_catalog(_SITE)
    return ConversationEngine(_SITE, models, extensions=extensions)


async def ask(question: Question, engine: ConversationEngine, models: Models):
    """Return what is wrong with the reply to one question, or nothing."""
    reply = await engine.turn(TurnRequest(query=question.text), "check-models")
    summary = False
    if question.dataset and reply.status == "ok":
        payload = {
            "question": question.text,
            "dataset": question.dataset,
            "fact": question.fact,
        }
        with suppress(BackendFailure, TimeoutError):
            summary = await models.call(
                "conversation_overview", payload, OVERVIEW_DEADLINE_S
            )
    if models.silent:
        silent = " and the ".join(sorted(models.silent))
        return f"no usable reply from the {silent}", reply._let_through
    return _fault(question, reply, summary), reply._let_through


def _fault(question: Question, reply: TurnResponse, summary: bool | None):
    if reply.status not in {"ok", "rejected"}:
        return f"no usable reply from the {_role('conversation_plan')}"
    if (reply.status == "ok") != bool(question.topic):
        if question.topic:
            return "refused, although it asks for data"
        return "searched, although it asks for no data"
    state = reply.state.model_dump(exclude_defaults=True)
    if not re.search(question.topic, state.get("topic", ""), re.I):
        return "the subject got lost"
    found = {name: state.get(name) for name in ("time", "formats")}
    for name, value in found.items():
        if value != question.filters.get(name):
            return f"the filter for {name} is wrong"
    if question.dataset and summary is False:
        return "the summary says nothing that the dataset supports"
    return ""


def _used(models: Models, trace: StageTrace | None):
    tokens = {"answer model": Counter()}
    for operation, rows in trace.model_calls.items() if trace else ():
        for row in rows:
            counts = tokens.setdefault(_role(operation), Counter())
            counts.update(row)
            counts["unreported"] += "prompt_eval_count" not in row
    calls = ", ".join(f"{n} to the {role}" for role, n in models.asked.items())
    used = (f"the {role} {_tokens(counts)}" for role, counts in tokens.items())
    return "; ".join([f"calls: {calls}", *used])


def _tokens(counts: Counter[str]):
    """Say how many tokens a model used, as far as its service reports them."""
    read, wrote = counts["prompt_eval_count"], counts["eval_count"]
    if counts["unreported"] and not read:
        return "reported no tokens"
    some = " in the calls that reported them" if counts["unreported"] else ""
    return f"read {read:.0f} tokens and wrote {wrote:.0f}{some}"


def check(numbers: Sequence[int], pause: float = 0):
    """Ask the questions one after the other and print each result."""
    extensions = extensions_from_environment()
    wrong, judged = 0, []
    for number in numbers:
        if number != numbers[0]:
            time.sleep(pause)
        question, models = QUESTIONS[number - 1], Models()
        models.summary = extensions.summary
        engine = engine_without_catalog(models, extensions)
        started = time.monotonic()
        with capture_stages(True, metrics=True) as trace:
            fault, let_through = asyncio.run(ask(question, engine, models))
        elapsed = time.monotonic() - started
        print(f"{number}. {question.text}")
        print(f"   {'Wrong: ' + fault if fault else 'Right'}")
        print(f"   {elapsed:.1f} s; {_used(models, trace)}")
        wrong += bool(fault)
        if let_through is not None:
            judged.append((bool(question.topic), let_through))
    by_whom = " by the answer model" if checked_by_answer_model() else ""
    print(
        f"Subject check{by_whom}: "
        f"{len(judged)} of {len(numbers)} messages judged, "
        f"{judged.count((True, False))} refused by mistake, "
        f"{judged.count((False, True))} let through by mistake."
    )
    return wrong


def verdict(asked: int, wrong: int):
    """Say in words whether the site can open with these models."""
    right = f"{asked - wrong} of {asked} questions are right."
    if wrong > MAX_WRONG or (wrong and asked == 1):
        return False, f"Not good enough to open the site. {right}"
    if asked < len(QUESTIONS):
        return True, f"{right} Ask all of them before you open the site."
    return True, f"Good enough to open the site. {right}"


def main(arguments: Sequence[str] | None = None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--question",
        type=int,
        choices=range(1, len(QUESTIONS) + 1),
        help="ask only this one, to save the quota of the service",
    )
    parser.add_argument(
        "--pause",
        type=float,
        default=0,
        metavar="SECONDS",
        help="wait between two questions, for a service with a limit a minute",
    )
    options = parser.parse_args(arguments)
    # Say why a model can't answer. All else in the logs is for the site.
    logging.basicConfig(format="   Why: %(message)s", level=logging.CRITICAL)
    setup_errors.LOGGER.setLevel(logging.WARNING)
    numbers = (
        [options.question]
        if options.question
        else list(range(1, len(QUESTIONS) + 1))
    )
    try:
        good, words = verdict(len(numbers), check(numbers, options.pause))
    except SettingsError as error:
        for mistake in error.mistakes:
            print(f"wrong: {mistake}")
        return 1
    print(words)
    return 0 if good else 1


if __name__ == "__main__":
    raise SystemExit(main())
