"""The operator gets a list of uploads that may be advertising."""

import io
import json
from contextlib import redirect_stdout
from functools import partial
from hashlib import sha256
from http.client import IncompleteRead
from pathlib import Path
from subprocess import TimeoutExpired
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

import tomllib

from depositarai.api.shared.model_transport import ModelTransport
from depositarai.conditions.fact_question import MODEL, MODEL_SHA
from depositarai.model_policy import ANSWER_MODEL, ANSWER_MODEL_DIGEST
from depositarai.ollama import MAX_VISIBLE_CHARS, OPTIONS
from depositarai.operations import cli
from depositarai.operations.deployment.refresh import (
    find_facts,
    upload_groups,
)
from depositarai.transport.http import HTTPResponse
from tests.metadata_sync.sync_fixture import dataset

from .test_catalog_report import CatalogFixture

LINK = "See https://example.org/start"
SIZES = {"size": 9, "size_vram": 9, "context_length": 16384}


def upload(number, day="2026-03-01T09:30:00", **changes):
    row = {"notes": LINK, "metadata_created": day, **changes}
    return dataset(number, **row)


def uploads(*numbers, **changes):
    return [upload(number, **changes) for number in numbers]


def reply(verdict="advertising", **changes):
    """Return what Ollama says when a question has its answer."""
    text = json.dumps({"reason": "測試", "verdict": verdict})
    whole = {"done": True, "done_reason": "stop", "message": {"content": text}}
    return {**whole, **changes}


class UploadGroups(CatalogFixture):
    def setUp(self):
        super().setUp()
        self.models = {ANSWER_MODEL: ANSWER_MODEL_DIGEST, MODEL: MODEL_SHA}
        self.loaded = ANSWER_MODEL
        self.env = [{"name": "SEARCH_API_SCOPE_USE", "value": "answer"}]
        self.peers = ["192.0.2.7"]
        self.replies = []
        self.log = []
        clock = SimpleNamespace(monotonic=lambda: 100, sleep=self.log.append)
        wire = SimpleNamespace(send=lambda *a, **k: self.send(*a, **k))
        self.enterContext(patch.object(upload_groups, "time", clock))
        self.enterContext(
            patch.multiple(
                find_facts,
                time=clock,
                Cluster=self.cluster,
                ModelTransport=partial(ModelTransport, transport=wire),
            )
        )

    def cluster(self, config, deadline):
        self.assertEqual((str(self.root), 160), (config["root"], deadline))
        return SimpleNamespace(get=self.deployment, peer=self.peer)

    def deployment(self, kind, name):
        self.assertEqual(("deployment", "conversation-api"), (kind, name))
        spec = {"containers": [{"env": self.env}]}
        return {"spec": {"template": {"spec": spec}}}

    def peer(self, service):
        self.assertEqual("answer-model", service)
        [peer] = self.peers
        return peer

    def send(self, request, *, timeout, max_bytes):
        address = urlsplit(request.url)
        self.assertEqual("192.0.2.7", address.hostname)
        status, models = 200, self.models
        if address.path == "/api/ps":
            models = {self.loaded: self.models[self.loaded]}
        if address.path == "/api/chat":
            self.log.append(json.loads(request.body))
            # Another model would leave the cards for this question.
            self.assertEqual(ANSWER_MODEL, self.loaded)
            value = self.replies.pop(0)
            if isinstance(value, Exception):
                raise value
            if isinstance(value, int):
                status, value = value, {}
        else:
            value = {
                "models": models
                and [
                    {"name": name, "digest": digest, **SIZES}
                    for name, digest in models.items()
                ]
            }
        body = json.dumps(value).encode()
        return HTTPResponse(status, (), body, request.url)

    def listed(self, code=0):
        """Return the lines of the list."""
        output = io.StringIO()
        command = [self.command, str(self.config), "--advertising"]
        with redirect_stdout(output), patch("sys.argv", ["depositarai"]):
            self.assertEqual(code, cli.main(command))
        return output.getvalue().splitlines()

    def labels(self, code=0):
        lines = self.listed(code)
        return [row.split(":")[0] for row in lines if row[:2] != "  "]

    def groups(self, *rows):
        """Return the datasets of each group, by the number in their name."""
        self.catalog(*rows)
        self.peers = []  # Without an answer, the list has every dataset.
        groups = []
        for line in self.listed()[1:]:
            if line.startswith("  "):
                groups[-1].append(int(line.split()[0].rpartition("-")[2]))
            else:
                groups.append([])
        return groups

    def test_the_question_is_the_one_of_the_measurement(self):
        notes = LINK + "\n and http://www2.EXAMPLE.net:80"
        both = {"notes": notes, "organization": {"id": "a", "title": "Lab"}}
        rows = [
            upload(n, f"2026-03-{n + 9}T08:00:00", **both)
            for n in range(1, 15)
        ]
        rows[1].update(title="長" * 201, notes=notes + " long" * 100)
        rows[2].update(notes="", remarks=notes)
        self.catalog(*reversed(rows))
        self.replies = [reply("ordinary")]
        self.listed()
        [gap, sent] = self.log
        self.assertEqual(1, gap)
        # The program of the measurement had this prompt and this schema.
        [prompt, question] = [m["content"] for m in sent.pop("messages")]
        measured = json.dumps([prompt, sent.pop("format")], ensure_ascii=False)
        self.assertEqual(
            "0962bdbd8aa1ae81a99974491e269e01a8da376daf57de8506e582c9a549c30c",
            sha256(measured.encode()).hexdigest(),
        )
        self.assertEqual(
            {
                "model": ANSWER_MODEL,
                "stream": False,
                "think": "low",
                "options": {**OPTIONS, "num_predict": 1024},
                "keep_alive": -1,
            },
            sent,
        )
        text = "See https://example.org/start and http://www2.EXAMPLE.net:80"
        records = [
            {"title": f"Dataset {n}", "description": text}
            for n in range(1, 13)
        ]
        records[1] = {
            "title": "長" * 200,
            "description": (text + " long" * 100)[:500],
        }
        expected = {
            "website": "example.net, example.org",
            "publisher": "Lab",
            "number_of_records": 14,
            "uploaded": "2026-03-10 to 2026-03-23",
            "records": records,
        }
        self.assertEqual(json.dumps(expected, ensure_ascii=False), question)

    def test_the_list_says_where_to_look(self):
        shop, town = "https://my-shop.test.", "http://town.test"
        lab = {"id": "one", "name": "lab"}
        self.catalog(
            *uploads(1, 2, 3, 4, notes=shop),
            upload(
                5,
                "2026-03-20",
                notes=shop,
                title="A\x1b[2J a@b.test 0912-345-678",
            ),
            *uploads(6, 7, 8, 9, organization=lab),
            *uploads(
                10, 11, 12, notes=town, organization={**lab, "title": "市"}
            ),
        )
        self.replies = [reply(), reply("ordinary"), reply("both")]
        site = "  https://data.depositar.io/dataset/dataset-"
        self.assertEqual(
            [
                "Maybe advertising: my-shop.test, 5 datasets, "
                "no organisation, 2026-03-01 to 2026-03-20",
                *(f"{site}{n}  Dataset {n}" for n in range(1, 5)),
                f"{site}5  A[2J [email removed]  [phone number removed]",
                "Looks ordinary: example.org, 4 datasets, "
                "lab, 2026-03-01 to 2026-03-01",
                "No answer: town.test, 3 datasets, "
                "市, 2026-03-01 to 2026-03-01",
                *(f"{site}{n}  Dataset {n}" for n in range(10, 13)),
            ],
            self.listed(),
        )
        # A visitor who waits gets the model between two questions.
        self.assertEqual([1, 1, 1], self.log[::2])

    def test_every_burst_of_uploads_is_a_group(self):
        first, last = "2026-01-01T10:00:00", "2026-01-31T10:00:00"
        late = "2026-01-31T10:00:01"
        for days, expected in (
            ((first, first), []),
            ((first, first, last), [[1, 2, 3]]),
            ((first, first, late), []),
            (("9999-12-31",) * 3, [[1, 2, 3]]),
            ((first, "soon", last), []),
            ((last, first + "+08:00", first), [[2, 3, 1]]),
            ((first, first, first, late, late, late), [[1, 2, 3], [4, 5, 6]]),
            ((first, last, last, late, late), [[2, 3, 4, 5]]),
            ((first, "2026-01-16", last, "2026-02-15"), [[1, 2, 3]]),
        ):
            with self.subTest(days=days):
                rows = [upload(n, day) for n, day in enumerate(days, 1)]
                self.assertCountEqual(expected, self.groups(*rows))

    def test_a_group_has_one_publisher_and_one_website(self):
        pair = uploads(1, 2, notes=f"{LINK} and {LINK}")
        self.assertEqual([], self.groups(*pair, upload(3, notes="None")))
        other = {"id": "one", "name": "one"}
        self.assertEqual([], self.groups(*pair, upload(3, organization=other)))
        rows = uploads(1, 2, 3, organization=other)
        self.assertEqual([[1, 2, 3]], self.groups(*rows))
        self.withdrawals.return_value = {"datasets": {rows[2]["id"]: {}}}
        self.assertEqual([], self.groups(*rows))

    def test_every_text_can_have_the_link(self):
        file = {"id": dataset(9)["id"], "url": "https://files.test/a.csv"}
        for changes in (
            {"title": LINK},
            {"remarks": "https://mary.lin@example.org/"},
            {"process_step": LINK},
            {"resources": [{**file, "name": LINK}]},
            {"resources": [{**file, "description": LINK}]},
            {"notes": "見HTTP://WWW2.Example.org請看"},
            {"notes": f"https://a.test, https://b.test and {LINK}"},
        ):
            with self.subTest(changes):
                row = upload(3, **{"notes": "", **changes})
                self.assertEqual([[1, 2, 3]], self.groups(*uploads(1, 2), row))

    def test_some_links_do_not_count(self):
        def groups(*names):
            links = " ".join("https://" + name for name in names)
            return len(self.groups(*uploads(1, 2, 3, notes=links)))

        own = "data.depositar.io", "depositar.io", "pid.depositar.io"
        self.assertEqual(0, groups(*own))
        self.assertEqual(1, groups("notdepositar.io"))
        # Half of such a name would join different websites.
        self.assertEqual(
            0, groups("www.台灣.tw", "café.test", "localhost/a.b")
        )
        for address, neighbour, other in (
            ("https://www.parks.test/data", "maps.parks.test", own[0]),
            ("https://data.taipei", "data.taipei", "casino.taipei"),
        ):
            site = SimpleNamespace(address=address)
            with patch.object(upload_groups, "SITE", site):
                self.assertEqual(0, groups(neighbour))
                self.assertEqual(1, groups(other))

    def test_without_a_group_nobody_is_asked(self):
        self.catalog(*uploads(1, 2))
        self.peers = []
        self.assertEqual(["No group found."], self.listed())

    def test_a_damaged_reply_is_no_answer(self):
        self.catalog(*uploads(1, 2, 3), *uploads(4, 5, 6, notes="http://a.b"))
        text = reply("ordinary")["message"]["content"]
        long = {"content": text + " " * MAX_VISIBLE_CHARS}
        for damaged in (
            reply("promotion"),
            reply(["ordinary"]),
            reply("ordinary", done_reason="length"),
            reply("ordinary", done=False),
            reply("ordinary", message=long),
            reply(message=None),
            reply(message={"content": "[]"}),
            reply(message={"content": text[:-1]}),
            [],
            500,
        ):
            with self.subTest(damaged):
                self.replies = [damaged, reply("ordinary")]
                self.assertEqual(
                    ["No answer", "Looks ordinary"], self.labels()
                )
                self.replies = [damaged, damaged]
                self.assertEqual(["No answer"] * 2, self.labels(1))

    def test_no_question_follows_when_the_model_fails(self):
        self.catalog(
            *uploads(1, 2, 3),
            *uploads(4, 5, 6, notes="http://a.b"),
            *uploads(7, 8, 9, notes="http://c.d"),
        )
        for error in (TimeoutError(), OSError(), IncompleteRead(b"")):
            with self.subTest(error):
                self.replies = [error]
                lines = self.listed(1)
                self.assertEqual(
                    "No answer, because the Pod answer-model doesn't answer.",
                    lines[0],
                )
                self.replies = [reply(), error]
                [_, *labels] = self.labels()
                self.assertEqual(
                    ["Maybe advertising", "No answer", "No answer"], labels
                )

    def test_the_program_of_the_night_keeps_the_cards(self):
        self.catalog(*uploads(1, 2, 3), *uploads(4, 5, 6, notes="http://a.b"))
        why = f"No answer, because {ANSWER_MODEL} isn't on the cards now."

        def start(seconds):
            if self.log:
                self.loaded = MODEL
            self.log.append(seconds)

        with patch.object(upload_groups.time, "sleep", start):
            self.replies = [reply("ordinary")]
            self.assertEqual(why, self.listed()[0])
            self.assertEqual([], self.replies)
            self.replies = [reply()]
            lines = self.listed()
        self.assertEqual(why, lines[0])
        self.assertTrue(lines[1].startswith("No answer: "))
        self.assertEqual([reply()], self.replies)

    def test_say_why_nobody_is_asked(self):
        self.catalog(*uploads(1, 2, 3))
        needs = f"the site's Ollama needs {ANSWER_MODEL}. See the handbook"
        card = "no answer model runs on a card of this machine"
        pod = "the Pod answer-model doesn't answer"
        for name, value, why in (
            ("models", {ANSWER_MODEL: "a" * 64}, needs),
            ("models", {MODEL: MODEL_SHA}, needs),
            ("env", [{"name": "SEARCH_API_ANSWER_ADDRESS"}], card),
            ("env", [{"name": "SEARCH_API_ANSWER_CPU"}], card),
            ("env", [{"name": "SEARCH_API_LITERAL_SEARCH"}], card),
            ("peers", [], pod),
            ("models", None, pod),
            ("send", Mock(side_effect=OSError), pod),
            (
                "deployment",
                Mock(side_effect=TimeoutExpired("kubectl", 35)),
                pod,
            ),
        ):
            with self.subTest(name, value=value):
                with patch.object(self, name, value):
                    lines = self.listed()
                self.assertEqual(f"No answer, because {why}.", lines[0])
                self.assertTrue(lines[1].startswith("No answer: example.org"))
                self.assertEqual(5, len(lines))
        self.assertEqual([], self.log)

    def test_a_package_has_the_prompt(self):
        project = tomllib.loads(Path("pyproject.toml").read_text())
        files = project["tool"]["setuptools"]["package-data"]
        self.assertIn("upload_groups.json", files[find_facts.__package__])
