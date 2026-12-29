"""Walk through whole conversations, in orders that nobody wrote down.

Each step is something that a visitor can do. The test remembers what the
visitor asked for, and compares each answer of the website with that.
"""

import logging
import re
from contextlib import redirect_stdout
from io import StringIO
from itertools import product
from types import SimpleNamespace
from typing import Any, NamedTuple
from unittest.mock import patch

import httpx
from hypothesis import note, settings, stateful
from hypothesis import strategies as st

from depositarai import eligibility
from depositarai.api.conversation.wire.types import (
    MAX_SAVED_SEARCHES,
    SearchState,
)
from depositarai.api.retrieval.retrieval_backend import condition_report
from depositarai.api.shared import catalog
from depositarai.api.shared.backend import BackendTimeout
from depositarai.catalog.bundle import CatalogBundle
from tests.support.dataset_fixtures import (
    ConversationFixture,
    condition_document,
    formats,
    in_memory,
    record_metadata,
    report,
    resource,
)
from tests.support.web_support import ORIGIN

from .fixtures import TurnFixture

SUBJECTS = ("氣候", "水質")
YEARS = ("2020", "2021")
FILES = ("CSV", "PDF")
# The catalog has one dataset for each of these.
DATASETS = tuple(product(SUBJECTS, YEARS, FILES))
# What nobody says about the file of a dataset.
FILE_TEXTS = (
    "created",
    "description",
    "file_name",
    "last_modified",
    "upload_segment",
    "url",
)
SHORT_LIST = 2


class Search(NamedTuple):
    """What the visitor wants to see now."""

    subject: str
    year: str = ""
    file: str = ""
    is_count: bool = False
    # What the index looked for, once it has been asked.
    words: str = ""

    def filters(self) -> dict[str, Any]:
        years = {"start": self.year, "end": self.year}
        return {
            "time": years if self.year else None,
            "formats": formats([self.file]) if self.file else None,
        }

    def state(self):
        state = SearchState(topic=self.subject, **self.filters())
        return state.model_dump(mode="json")

    def fits(self, dataset: tuple[str, str, str]):
        wanted = (self.subject, self.year, self.file)
        return all(w in ("", has) for w, has in zip(wanted, dataset))


def in_years(state: dict[str, Any]):
    """A message sets the year 2020, and a button its first and last day."""
    if not (time := state["time"]):
        return state
    start = time["start"].removesuffix("-01-01")
    end = time["end"].removesuffix("-12-31")
    return {**state, "time": {"start": start, "end": end}}


class Answer(NamedTuple):
    body: dict[str, Any]
    headers: dict[str, str]
    reply: dict[str, Any]
    # How many datasets were withdrawn by then.
    withdrawn: int
    edition: int


class SmallCatalog(ConversationFixture):
    """Give the index, the filters and the counts the same datasets."""

    def __init__(self):
        super().__init__()
        self.retrieve.side_effect = self.find
        documents, metadata, display = [], {}, {}
        rows = report(None, len(DATASETS))["results"]
        for row, (subject, year, file) in zip(rows, DATASETS, strict=True):
            row |= {"title": f"{subject}觀測站 {year} {file}", "notes": ""}
            row |= {"resource_count": 1, "resource_formats": [file]}
            documents.append(row)
            metadata[row["dataset_id"]] = {
                **record_metadata(row["title"]),
                **condition_document(year, year, [file]),
                "resource_evidence": [resource("data", file)],
                "resource_names": [],
            }
            display[row["dataset_id"]] = {
                "resources": [
                    dict.fromkeys(FILE_TEXTS, "")
                    | {"id": None, "name": "data", "format": file}
                    | {"size": None, "alternate_urls": ()}
                ],
                "process_step": "",
                "citation": {},
            }
        self.bundle = CatalogBundle(
            "a" * 64, "b" * 64, tuple(documents), {}, metadata, display=display
        )
        self.datasets = dict(zip(metadata, DATASETS, strict=True))
        self.withdrawn: set[str] = set()
        self.edition = 0

    def find(self, payload: dict[str, Any], _settings: Any):
        found = report(payload["query"], 0, conditions=payload["conditions"])
        states = self.report(list(self.datasets), payload["conditions"])
        found["results"] = [
            row
            for key, row in self.bundle.by_id.items()
            if self.datasets[key][0] in payload["query"]
            and states["states"][key] == "match"
            and key not in payload["withdrawn"]
        ][: payload["top_k"]]
        return found

    def report(self, ids: list[str], conditions: dict[str, Any]):
        return condition_report(self.bundle, ids, conditions, None, None)

    def fitting(self, search: Search):
        return {
            key
            for key, dataset in self.datasets.items()
            if search.fits(dataset) and key not in self.withdrawn
        }

    async def call(
        self, operation: str, payload: dict[str, Any], timeout: float
    ):
        if operation == "condition_states":
            return self.report(payload["ids"], payload["conditions"])
        return await super().call(operation, payload, timeout)

    async def eligible(self, ids: list[str]):
        return self.withdrawn.isdisjoint(ids)

    async def snapshot(self):
        return f"{self.edition:064x}", f"{len(self.withdrawn):064x}"


class Visit(stateful.RuleBasedStateMachine):
    """One visitor at the website, which has the real conversation engine."""

    def __init__(self):
        super().__init__()
        self.site, self.catalog = TurnFixture(), SmallCatalog()
        # The logs of all walks would hide the steps of the one that fails.
        logging.disable()
        self.site.addCleanup(logging.disable, logging.NOTSET)
        self.site.enterContext(redirect_stdout(StringIO()))
        self.site.setUp()
        self.site.use_conversation_engine(self.catalog)
        self.site.upstream.eligible = self.catalog.eligible
        self.site.upstream.catalog_snapshot = self.catalog.snapshot
        bundle, withdrawn = self.catalog.bundle, self.catalog.withdrawn
        for change in (
            patch("asyncio.to_thread", in_memory),
            patch.object(catalog, "_bound_bundle", return_value=bundle),
            patch.object(eligibility, "EMPTY", SimpleNamespace(ids=withdrawn)),
        ):
            self.site.enterContext(change)
        self.now, self.sent = 0.0, 0
        self.site.store.clock = lambda: self.now
        self.open_page()

    def teardown(self):
        self.site.doCleanups()

    def open_page(self):
        opened = self.site.client.post(
            "/api/session", json={}, headers={"Origin": ORIGIN}
        )
        token = opened.raise_for_status().json()["token"]
        self.site.headers["Accept"] = "application/json; depositar-session=2"
        self.site.headers["Authorization"] = "Bearer " + token
        self.version, self.search = 0, Search("")
        # The searches that the page links to, by the number of their answer.
        self.links: dict[int, Search] = {}
        self.cards: list[str] = []
        self.has_more = False
        self.last: Answer | None = None

    def post(self, body: dict[str, Any]):
        """Send a question or a click with a new number for its attempt."""
        self.sent += 1
        attempt = f"v2:{self.version}:{self.sent:032x}"
        headers = {**self.site.headers, "X-Search-Turn": attempt}
        body = {"version": self.version, "top_k": SHORT_LIST, **body}
        self.catalog.calls.clear()
        reply = self.site.client.post("/api/turn", json=body, headers=headers)
        note(f"{body} -> {reply.status_code}")
        return body, headers, reply

    def repeat_the_last_question(self):
        return self.site.client.post(
            "/api/turn", json=self.last.body, headers=self.last.headers
        )

    def send(self, search: Search, **body: Any):
        """Each answer shows the filters that the visitor asked for."""
        body, headers, reply = self.post(body)
        assert reply.status_code == 200, reply.text
        self.version += 1
        withdrawn = len(self.catalog.withdrawn)
        self.last = Answer(
            body, headers, reply.json(), withdrawn, self.catalog.edition
        )
        self.check_withdrawn(reply)
        assert self.last.reply["version"] == self.version
        result = self.last.reply["result"]
        assert in_years(result["state"]) == search.state()
        return result

    def check_withdrawn(self, reply: httpx.Response):
        """A dataset that the operator withdrew is in no answer."""
        assert not [k for k in self.catalog.withdrawn if k in reply.text]

    def check_list(
        self, result: dict[str, Any], search: Search, size: int = SHORT_LIST
    ):
        """The list has only datasets that fit, and its numbers are right."""
        assert result["status"] == "ok"
        fitting, shown = self.catalog.fitting(search), result["search"]
        self.cards = [card["dataset_id"] for card in shown["cards"]]
        assert fitting.issuperset(self.cards)
        assert len(set(self.cards)) == len(self.cards)
        assert len(self.cards) == min(size, len(fitting))
        self.has_more = shown["more_relevant"]
        assert self.has_more == (len(fitting) > size)
        if search.is_count:
            text = result.get("followup_notice", {}).get("text", "")
            number = re.match(r"有 (\d+) 筆資料集|沒有資料集", text)
            assert number, f"no number of datasets: {text!r}"
            assert int(number[1] or 0) == len(fitting)
        else:
            # A filter, a link and "show more" keep the words of the search.
            (asked,) = [
                payload["query"]
                for operation, payload, _ in self.catalog.calls
                if operation == "retrieve"
            ]
            assert asked == (search.words or asked)
            search = search._replace(words=asked)
        self.search = search
        # A search that comes again has one link, to its newest answer.
        links = {v: old for v, old in self.links.items() if old != search}
        links[self.version] = search
        self.links = dict([*links.items()][-MAX_SAVED_SEARCHES:])

    def check_changes(self, result: dict[str, Any], search: Search):
        """The page says which filters stayed, went and came."""
        before, after = self.search.filters(), search.filters()
        if not self.search.subject or not any(
            [*before.values(), *after.values()]
        ):
            assert result.get("changes") is None
            return
        for name, old in before.items():
            new = after[name]
            assert {
                side: in_years(filters)[name]
                for side, filters in result["changes"].items()
            } == {
                "kept": old if old == new else None,
                "removed": old if old != new else None,
                "added": new if old != new else None,
            }

    @stateful.invariant()
    def a_reload_shows_the_same_searches(self):
        reply = self.site.client.get("/api/session", headers=self.site.headers)
        resume = reply.raise_for_status().json().get("resume")
        if self.last is None:
            assert resume is None
            return
        assert resume["version"] == self.version
        assert {
            saved["version"]: in_years(saved["state"])
            for saved in resume["searches"]
        } == {version: old.state() for version, old in self.links.items()}
        assert self.last.reply.get("search_versions", []) == [*self.links]

    @stateful.precondition(lambda self: self.last is not None)
    @stateful.invariant()
    def a_lost_answer_comes_back(self):
        reply = self.site.client.get("/api/session", headers=self.last.headers)
        self.check_withdrawn(reply)
        result = self.last.reply["result"]
        counted = result.get("catalog_count") or (
            self.search.is_count and result["search"] is not None
        )
        if counted and self.catalog.edition != self.last.edition:
            assert reply.json() == {
                "status": "committed",
                "version": self.version,
            }
        elif self.last.withdrawn == len(self.catalog.withdrawn):
            assert reply.json() == self.last.reply

    def ask(self, search: Search, query: str, **plan: Any):
        self.catalog.plan = {"kind": "refine", **plan}
        result = self.send(search, query=query)
        self.check_changes(result, search)
        self.check_list(result, search)

    def has_searched(self):
        return bool(self.links)

    def shows_a_dataset(self):
        return bool(self.cards) and self.cards[0] not in self.catalog.withdrawn

    @stateful.rule(
        subject=st.sampled_from(SUBJECTS),
        more=st.sampled_from(("", "觀測站")),
        year=st.sampled_from(("", *YEARS)),
        file=st.sampled_from(("", *FILES)),
    )
    def ask_for_a_subject(self, subject: str, more: str, year: str, file: str):
        words = [subject + more, year and year + " 年", file]
        self.ask(
            Search(subject, year, file),
            "，".join(filter(None, words)),
            kind="new_search",
            topic=subject,
            roles={file: "only"} if file else {},
        )

    @stateful.precondition(lambda self: not self.links)
    @stateful.rule()
    def search_a_refused_question_anyway(self):
        subject = SUBJECTS[0]
        self.catalog.scope = {"decision": "out_of_scope"}
        refused = self.send(Search(""), query=subject)
        assert refused["status"] == "rejected"
        self.catalog.plan = {"kind": "new_search", "topic": subject}
        token = refused["search_anyway"]
        search = Search(subject)
        result = self.send(search, query=subject, search_anyway=token)
        self.check_list(result, search)
        self.catalog.scope = {"decision": "search"}

    @stateful.precondition(has_searched)
    @stateful.rule(year=st.sampled_from(YEARS))
    def ask_for_a_year(self, year: str):
        search = self.search._replace(year=year, is_count=False)
        self.ask(search, f"只要 {year} 年", roles={"1": "include"})

    @stateful.precondition(has_searched)
    @stateful.rule(file=st.sampled_from((*FILES, "")))
    def ask_for_a_format(self, file: str):
        query = f"改成 {file}" if file else "不限格式"
        role = "only" if file else "remove"
        search = self.search._replace(file=file, is_count=False)
        self.ask(search, query, roles={"1": role})

    @stateful.precondition(lambda self: self.search.year or self.search.file)
    @stateful.rule(data=st.data())
    def change_a_filter_with_a_button(self, data: st.DataObject):
        buttons = self.last.reply["condition_editor"]["ids"]
        group = data.draw(st.sampled_from(sorted(buttons)))
        name, values = {
            "time": ("year", YEARS),
            "formats_include": ("file", FILES),
        }[group]
        new = data.draw(st.sampled_from(("", *values)))
        edit: dict[str, Any] = {"op": "remove", "id": buttons[group]}
        if new:
            value = (
                {"start_year": int(new), "end_year": int(new)}
                if name == "year"
                else {"values": [new], "mode": "any"}
            )
            edit |= {"op": "update", "value": {"group": group, **value}}
        search = self.search._replace(**{name: new}, is_count=False)
        self.check_list(self.send(search, edit=edit), search)

    @stateful.precondition(lambda self: self.has_more)
    @stateful.rule()
    def show_more(self):
        result = self.send(self.search, edit={"op": "repeat"}, top_k=20)
        self.check_list(result, self.search, size=20)

    @stateful.precondition(lambda self: len(self.links) > 1)
    @stateful.rule(data=st.data())
    def go_back_to_an_earlier_search(self, data: st.DataObject):
        version = data.draw(st.sampled_from([*self.links][:-1]))
        search = self.links[version]
        edit = {"op": "restore", "version": version}
        self.check_list(self.send(search, edit=edit), search)

    @stateful.precondition(has_searched)
    @stateful.rule()
    def count(self):
        self.catalog.plan = {"kind": "count"}
        result = self.send(self.search, query="這些有幾筆資料集？")
        if self.catalog.fitting(self.search):
            # A count drops the words beside the subject.
            search = self.search._replace(is_count=True, words="")
            self.check_list(result, search)
        else:
            assert result["search"] is None

    @stateful.precondition(shows_a_dataset)
    @stateful.rule()
    def ask_about_the_first_dataset(self):
        self.catalog.plan = {"kind": "refine", "list": self.search.subject}
        result = self.send(self.search, query="第一筆有幾個檔案？")
        assert result["search"] is None
        title = self.catalog.bundle.by_id[self.cards[0]]["title"]
        assert title in result["message"]["text"]

    @stateful.rule()
    def ask_about_the_site(self):
        self.catalog.scope = {"decision": "out_of_scope"}
        self.catalog.opinion = {"asks_for": "this_site"}
        self.catalog.site_section = {"about": "cost_or_licence"}
        result = self.send(self.search, query="這個網站收費嗎")
        assert result["about_site"] == "help#terms"
        assert result["search"] is None
        self.check_changes(result, self.search)
        self.catalog.scope = {"decision": "search"}
        self.catalog.opinion = {"asks_for": "nothing"}

    @stateful.precondition(lambda self: self.last is not None)
    @stateful.rule()
    def change_catalog_before_recovery(self):
        self.catalog.edition += 1

    @stateful.precondition(has_searched)
    @stateful.rule()
    def say_thanks(self):
        self.catalog.plan = {"kind": "clarify"}
        result = self.send(self.search, query="謝謝")
        assert result["search"] is None
        self.check_changes(result, self.search)

    @stateful.precondition(has_searched)
    @stateful.rule(is_late=st.booleans())
    def ask_while_the_model_fails(self, is_late: bool):
        """Then the question changes nothing, as the next checks show."""
        broken = {"kind": "broken", "outside_schema": True}
        self.catalog.plan = BackendTimeout() if is_late else broken
        *_, reply = self.post({"query": "改找潮汐"})
        assert reply.status_code == 503

    @stateful.precondition(shows_a_dataset)
    @stateful.rule()
    def withdraw_the_first_dataset(self):
        self.catalog.withdrawn.add(self.cards[0])

    @stateful.precondition(lambda self: self.last is not None)
    @stateful.rule()
    def send_the_last_question_twice(self):
        """The site doesn't search again."""
        self.catalog.calls.clear()
        assert self.repeat_the_last_question().status_code == 409
        assert not self.catalog.calls

    @stateful.precondition(lambda self: self.version > 2)
    @stateful.rule(is_break=st.booleans())
    def start_a_new_search(self, is_break: bool):
        """The button and a long break both end the search."""
        client, headers = self.site.client, self.site.headers
        if is_break:
            self.now += self.site.store.ttl
        else:
            client.delete("/api/session", headers=headers).raise_for_status()
        assert client.get("/api/session", headers=headers).status_code == 410
        assert self.repeat_the_last_question().status_code == 410
        self.open_page()


# The nightly run takes other walks each time, so more and longer ones. A
# conversation ends after 20 questions.
TestVisit = Visit.TestCase
TestVisit.settings = settings(
    max_examples=30 if settings.default.derandomize else 160,
    stateful_step_count=12 if settings.default.derandomize else 19,
)
