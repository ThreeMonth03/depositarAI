"""At night, a model looks for missing entries and leaves the cards again."""

import json
import re
import signal
import subprocess
import sys
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

from depositarai import private_io
from depositarai.api.conversation.dataset_check import check_dataset
from depositarai.api.conversation.scope import CHECK_TIMEOUT_S
from depositarai.api.shared.config import Settings
from depositarai.api.shared.model_transport import ModelTransport
from depositarai.catalog.build.builder import build_bundle
from depositarai.conditions import found_facts
from depositarai.conditions.fact_question import MODEL, MODEL_SHA
from depositarai.eligibility import FILE_NAME, encode
from depositarai.model_policy import ANSWER_MODEL, ANSWER_MODEL_DIGEST
from depositarai.ollama import OPTIONS
from depositarai.operations.deployment.refresh import find_facts, visibility
from depositarai.operations.deployment.refresh.record import STATE
from depositarai.operations.shared.paths import repository_root
from depositarai.transport.http import HTTPResponse
from tests.support.described_datasets import FILES, GAPS, LONG, RECORDS

from .test_file_problems import ReportFixture, save

# What the model quotes: the first words of the title.
QUOTES = {row["id"]: " ".join(row["title"].split()[:4]) for row in RECORDS}
SIZES = {"size": 9, "size_vram": 9, "context_length": 16384}
# Measured on two cards, rounded up.
LOAD, QUESTION = 11, 15


class Ollama:
    """A stand-in with room for one model, and with a clock of its own."""

    def __init__(self):
        self.now = 0.0
        self.models = {MODEL: MODEL_SHA, ANSWER_MODEL: ANSWER_MODEL_DIGEST}
        self.loaded = ANSWER_MODEL
        self.log: list[str] = []
        self.questions = 0
        self.replied = 0.0
        # What happens during the question with this number.
        self.visitor = self.failure = self.cut = self.stop = 0
        self.broken = ""  # A record with this title always fails.
        self.refused: dict[str, tuple[int, dict]] = {}  # Loads that fail.

    def monotonic(self):
        return self.now

    def sleep(self, seconds: float):
        self.now += seconds
        if seconds > find_facts.GAP_SECONDS:
            self.log.append(f"pause {seconds}")

    def send(self, request, *, timeout, max_bytes):
        parsed = urlsplit(request.url)
        assert (parsed.hostname, parsed.port) == ("192.0.2.7", 11434)
        path, status, start = parsed.path, 200, self.now
        if path == "/api/tags":
            names = self.models
            value = {
                "models": [{"name": n, "digest": names[n]} for n in names]
            }
        elif path == "/api/ps":
            # A visitor who waited has the cards by now.
            assert self.now >= self.replied + 1
            row = {"name": self.loaded, "digest": self.models[self.loaded]}
            value = {"models": [{**row, **SIZES}]}
        else:
            assert (request.method, path) == ("POST", "/api/chat")
            asked = json.loads(request.body)
            if not asked["messages"] and asked["model"] in self.refused:
                status, value = self.refused[asked["model"]]
            else:
                value = self.chat(asked)
            # A message that came at the start still gets its checks.
            assert self.now - start + LOAD < CHECK_TIMEOUT_S
        body = json.dumps(value).encode()
        return HTTPResponse(status, (), body, request.url)

    def chat(self, asked):
        assert asked["keep_alive"] == -1
        # With another size, Ollama would load the model once more.
        assert asked["options"]["num_ctx"] == OPTIONS["num_ctx"]
        if asked["model"] != self.loaded:
            self.loaded = asked["model"]
            self.log.append("load " + asked["model"])
            self.now += LOAD
        if not asked["messages"]:
            return {"done": True, "done_reason": "load"}
        assert self.loaded == MODEL
        assert asked["think"] is False
        self.questions += 1
        self.log.append("question")
        self.now += QUESTION
        self.replied = self.now
        title = json.loads(asked["messages"][1]["content"]).get("title")
        if self.questions == self.failure or title == (self.broken or 0):
            raise OSError("Ollama transport failed")
        if self.questions == self.stop:
            signal.raise_signal(signal.SIGTERM)
        text = self.reply(asked)
        if self.questions == self.visitor:
            # The request of a visitor has waited until now.
            self.loaded = ANSWER_MODEL
            self.log.append("visitor")
        cut = self.questions == self.cut
        return {
            "done": True,
            "done_reason": "length" if cut else "stop",
            "message": {"content": text[: 9 if cut else None]},
        }

    def reply(self, asked):
        """Quote the title for each entry, and accept each quote."""
        entry = {"about": "data", "states": "yes"}
        texts = json.loads(asked["messages"][1]["content"])
        if "passages" not in texts:
            quote = " ".join(texts["title"].split()[:4])
            entry = {"quote": quote, "value": "", "states": "yes"}
        return json.dumps(dict.fromkeys(asked["format"]["required"], entry))


class FindFacts(ReportFixture):
    command = "find-facts"

    def setUp(self):
        super().setUp()
        self.withdrawals = self.enterContext(
            patch.object(visibility, "run", return_value={"datasets": {}})
        )
        self.ollama = Ollama()
        self.addCleanup(
            signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM)
        )
        self.mounts = [{"name": "found-facts"}]
        self.env = [{"name": "SEARCH_API_SCOPE_USE", "value": "answer"}]
        self.peers = ["192.0.2.7"]
        self.api = "conversation-api"
        self.enterContext(
            patch.multiple(
                find_facts,
                time=self.ollama,
                Cluster=lambda *_: SimpleNamespace(
                    get=self.deployment, peer=self.peer
                ),
                ModelTransport=partial(ModelTransport, transport=self.ollama),
            )
        )
        self.catalog(*RECORDS)
        self.folder = self.cache / found_facts.FOLDER
        self.folder.mkdir(mode=0o700)
        self.file = self.folder / found_facts.ANSWERS_FILE

    def deployment(self, kind, name):
        self.assertEqual(("deployment", self.api), (kind, name))
        container = {"volumeMounts": self.mounts, "env": self.env}
        return {"spec": {"template": {"spec": {"containers": [container]}}}}

    def peer(self, service):
        self.assertEqual("answer-model", service)
        [peer] = self.peers
        return peer

    def catalog(self, *rows):
        source = self.root / "input.jsonl"
        source.write_text("".join(json.dumps(row) + "\n" for row in rows))
        built = build_bundle(source, self.cache, resource_context=FILES)
        self.active = {**self.catalog_identity(built), "slot": "first"}
        save(self.config, {"root": str(self.root), "seed": self.active})

    def found(self, dataset):
        """Return the passages that the page of a dataset gets."""
        (self.root / FILE_NAME).write_bytes(encode(0, {}))
        settings = Settings(
            "a" * 40,
            self.active["manifest"],
            Path(self.active["bundle_path"]),
            self.config,
            eligibility_root=self.root,
            found_facts_root=self.folder,
        )
        items = check_dataset(settings, dataset, found=True).check.items
        return {
            key: row.found.quote for key, row in items.items() if row.found
        }

    def test_the_page_shows_what_the_model_finds(self):
        self.assertEqual("2 of 2 datasets have an answer.\n", self.report())
        self.assertEqual(
            ["load " + MODEL, *["question"] * 4, "load " + ANSWER_MODEL],
            self.ollama.log,
        )
        for dataset in (GAPS, LONG):
            found = self.found(dataset)
            self.assertEqual({QUOTES[dataset]}, set(found.values()))
        self.assertNotIn("contents", self.file.read_text())
        self.assertEqual(0o600, self.file.stat().st_mode & 0o777)

    def test_nobody_asks_twice_about_the_same_record(self):
        self.report()
        before = self.file.read_bytes()
        self.ollama.log.clear()
        self.assertIn("2 of 2", self.report())
        self.assertEqual([], self.ollama.log)
        self.assertEqual(before, self.file.read_bytes())
        changed = [
            {**row, "title": "Later: " + row["title"]}
            if row["id"] == LONG
            else row
            for row in RECORDS
        ]
        self.catalog(*changed)
        self.assertEqual({}, self.found(LONG))
        self.assertIn("2 of 2", self.report())
        self.assertEqual(2, self.ollama.log.count("question"))
        self.assertTrue(self.found(LONG))
        self.assertEqual(2, len(json.loads(self.file.read_bytes())))

    def test_the_answer_about_a_withdrawn_dataset_goes(self):
        self.report()
        self.withdrawals.return_value = {"datasets": {LONG: {}}}
        self.assertIn("1 of 1", self.report())
        self.assertNotIn(QUOTES[LONG], self.file.read_text())
        self.assertEqual({}, self.found(LONG))
        self.assertTrue(self.found(GAPS))

    def test_a_visitor_gets_the_cards_for_a_while(self):
        for number in (1, 2):
            with self.subTest(question=number):
                self.file.unlink(missing_ok=True)
                self.ollama.log.clear()
                self.ollama.questions = 0
                self.ollama.visitor = number
                self.assertIn("2 of 2", self.report())
                self.assertEqual(
                    [
                        "load " + MODEL,
                        *["question"] * number,
                        *("visitor", "pause 300", "load " + MODEL),
                        *["question"] * (4 - number),
                        "load " + ANSWER_MODEL,
                    ],
                    self.ollama.log,
                )

    def test_an_error_ends_the_night_and_brings_the_answer_model_back(self):
        self.ollama.failure = 3
        self.assertIn("transport failed", self.report(code=1))
        self.assertEqual("load " + ANSWER_MODEL, self.ollama.log[-1])
        self.assertEqual(1, len(json.loads(self.file.read_bytes())))
        self.assertIn("2 of 2", self.report())

    def test_a_stop_brings_the_answer_model_back(self):
        self.ollama.stop = 3
        with self.assertRaises(SystemExit) as stopped:
            self.report()
        self.assertIsNone(stopped.exception.code)
        self.assertEqual("load " + ANSWER_MODEL, self.ollama.log[-1])
        self.assertEqual(1, len(json.loads(self.file.read_bytes())))

    def test_a_model_that_does_not_load_ends_the_night(self):
        for reply in ((500, {"done": True}), (200, {"error": "no memory"})):
            for model, questions in ((MODEL, 0), (ANSWER_MODEL, 4)):
                with self.subTest(reply=reply, model=model):
                    self.file.unlink(missing_ok=True)
                    self.ollama.log.clear()
                    self.ollama.refused = {model: reply}
                    self.assertIn(f"can't load {model}", self.report(code=1))
                    asked = self.ollama.log.count("question")
                    self.assertEqual(questions, asked)

    def test_a_record_that_always_fails_lets_the_others_pass(self):
        titles = {row["id"]: row["title"] for row in RECORDS}
        for broken, other in ((GAPS, LONG), (LONG, GAPS)):
            with self.subTest(broken=broken):
                self.file.unlink(missing_ok=True)
                self.ollama.broken = titles[broken]
                for _night in range(30):
                    self.report(code=1)
                self.assertTrue(self.found(other))
                self.assertEqual({}, self.found(broken))

    def test_only_one_run_works_at_a_time(self):
        with private_io.locked_directory(self.folder):
            self.assertIn("Try again later", self.report(code=1))
        self.assertEqual([], self.ollama.log)
        self.assertIn("2 of 2", self.report())

    def test_the_night_ends_on_time(self):
        # A dataset needs two questions.
        with patch.object(find_facts, "MAX_SECONDS", 20):
            self.assertIn("1 of 2", self.report())
            self.assertEqual("load " + ANSWER_MODEL, self.ollama.log[-1])
            self.assertIn("2 of 2", self.report())

    def test_a_cut_reply_counts_as_no_answer(self):
        self.ollama.cut = 1
        self.assertIn("2 of 2", self.report())
        self.assertEqual(3, self.ollama.log.count("question"))
        answers = json.loads(self.file.read_bytes()).values()
        self.assertEqual(1, list(answers).count({}))

    def test_a_broken_file_only_costs_the_old_answers(self):
        for content in (b"{", b"[]", b"", b"null", b"5", b"[" * 9999):
            with self.subTest(content=content[:9]):
                self.ollama.log.clear()
                self.file.write_bytes(content)
                self.file.chmod(0o600)
                self.assertIn("2 of 2", self.report())
                self.assertEqual(4, self.ollama.log.count("question"))

    def test_right_answers_stay_beside_a_damaged_row(self):
        self.report()
        rows = json.loads(self.file.read_bytes())
        for damaged in (5, None, {"place": 5}):
            with self.subTest(row=damaged):
                self.ollama.log.clear()
                broken = {**rows, next(iter(rows)): damaged}
                self.file.write_text(json.dumps(broken))
                self.assertIn("2 of 2", self.report())
                self.assertEqual(2, self.ollama.log.count("question"))
                self.assertEqual(rows, json.loads(self.file.read_bytes()))

    def test_a_file_with_other_rights_is_written_again(self):
        self.report()
        self.file.chmod(0o644)
        self.ollama.log.clear()
        self.assertIn("2 of 2", self.report())
        self.assertEqual([], self.ollama.log)
        self.assertEqual(0o600, self.file.stat().st_mode & 0o777)

    def test_say_why_there_is_nothing_to_do(self):
        self.mounts = [{"name": "catalog-bundle"}]
        self.assertIn("inputs.foundFacts is empty", self.report())
        self.mounts = [{"name": "found-facts"}]
        for change in (
            lambda: self.ollama.models.pop(MODEL),
            lambda: self.ollama.models.update({MODEL: "a" * 64}),
        ):
            change()
            self.assertIn(f"needs {MODEL}", self.report())
        # Without a model of its own, the site has no such Pod.
        self.peers.clear()
        for setting in ("ANSWER_ADDRESS", "ANSWER_CPU", "LITERAL_SEARCH"):
            self.env = [{"name": "SEARCH_API_" + setting, "value": "1"}]
            self.assertIn("no answer model runs on a card", self.report())
        self.assertEqual([], self.ollama.log)
        self.assertFalse(self.file.exists())

    def test_a_pod_that_is_not_ready_is_an_error(self):
        self.peers.clear()
        self.assertNotIn("needs", self.report(code=1))

    def test_a_failure_of_kubectl_is_an_error(self):
        failure = subprocess.CalledProcessError(1, "kubectl")
        with patch.object(self, "deployment", side_effect=failure):
            self.assertIn("kubectl", self.report(code=1))
        self.assertEqual([], self.ollama.log)

    def test_the_program_asks_the_api_that_the_refresh_has_made(self):
        slot = "ab" * 8
        active = {**self.active, "slot": slot}
        save(self.root / STATE, {"active": active})
        self.api = f"conversation-api-{slot}"
        self.assertIn("2 of 2", self.report())

    def test_a_missing_folder_is_an_error(self):
        self.folder.rmdir()
        self.report(code=1)
        self.assertEqual([], self.ollama.log)

    def test_the_program_reads_the_settings_before_the_site(self):
        module = find_facts.__name__
        program = (
            f"import sys, {module}; print('depositarai.site' in sys.modules)"
        )
        output = subprocess.check_output(
            [sys.executable, "-B", "-c", program],
            text=True,
            env={"PYTHONPATH": "src"},
        )
        self.assertEqual("False\n", output)

    def test_systemd_waits_for_the_last_question(self):
        folder = repository_root() / "deploy/systemd"
        text = (
            folder / "depositarai-k3s-find-facts.service.example"
        ).read_text()
        [minutes] = re.findall(r"TimeoutStartSec=(\d+)min", text)
        # The last dataset can need this twice: the look at the models, the
        # pause, a load and a question. Then the answer model has to load.
        look, question = 5, 90
        load, pause = find_facts.LOAD_SECONDS, find_facts.PAUSE_SECONDS
        once = find_facts.GAP_SECONDS + look + pause + load + question
        self.assertGreater(
            int(minutes) * 60, find_facts.MAX_SECONDS + 2 * once + load
        )
