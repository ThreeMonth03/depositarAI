"""At night, a model looks for missing entries and leaves the cards again."""

import errno
import json
import os
import re
import signal
import subprocess
import sys
from functools import partial
from http.client import IncompleteRead
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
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
from depositarai.operations.deployment.refresh.catalog_report import (
    checked_catalog,
)
from depositarai.operations.deployment.refresh.record import STATE
from depositarai.operations.shared.paths import repository_root
from depositarai.transport.http import HTTPResponse
from tests.support.described_datasets import FILES, GAPS, LONG, RECORDS
from tests.support.private_files import private_text

from .test_file_problems import ReportFixture, save

# What the model quotes: the first words of the title.
QUOTES = {row["id"]: " ".join(row["title"].split()[:4]) for row in RECORDS}
SIZES = {"size": 9, "size_vram": 9, "context_length": 16384}
# Measured on two cards, rounded up.
LOAD, QUESTION = 11, 15
CUT = '{"time": {'
BACK = f"{ANSWER_MODEL} is loaded.\n"
NO_MODEL = "This site has no answer model of its own.\n"


class Killed(BaseException):
    """Nothing in the program can answer this."""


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
        self.visitor = self.failure = self.stop = self.kill = 0
        self.fault = OSError("Ollama transport failed")
        self.stop_loading = ""  # A stop arrives while this model loads.
        self.damaged: dict[int, str] = {}  # The replies to these questions.
        self.status = 200  # Of the reply that names the loaded model.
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
            status = self.status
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
            if asked["model"] == self.stop_loading:
                signal.raise_signal(signal.SIGTERM)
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
            raise self.fault
        if self.questions == self.stop:
            signal.raise_signal(signal.SIGTERM)
        if self.questions == self.kill:
            raise Killed
        text = self.damaged.get(self.questions, self.reply(asked))
        if self.questions == self.visitor:
            # The request of a visitor has waited until now.
            self.loaded = ANSWER_MODEL
            self.log.append("visitor")
        return {
            "done": True,
            "done_reason": "length" if text == CUT else "stop",
            "message": {"content": text},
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
        # The replicas that the Deployments of an answer model want.
        self.peers, self.replicas = ["192.0.2.7"], [1]
        self.api = "conversation-api"
        self.enterContext(
            patch.multiple(
                find_facts,
                time=self.ollama,
                Cluster=lambda *_: SimpleNamespace(
                    get=lambda *names: self.deployment(*names), peer=self.peer
                ),
                ModelTransport=partial(ModelTransport, transport=self.ollama),
            )
        )
        self.catalog(*RECORDS)
        self.folder = self.cache / found_facts.FOLDER
        self.folder.mkdir(mode=0o700)
        self.file = self.folder / found_facts.ANSWERS_FILE

    def report(self, *options, code=0):
        """Do what systemd does: start the way back after each end."""
        try:
            return self.night(*options, code=code)
        finally:
            self.ollama.now += 1
            back = BACK if any(self.replicas) else NO_MODEL
            self.assertEqual(back, self.restore())

    def night(self, *options, code=0):
        return super().report(*options, code=code)

    def restore(self, code=0):
        return super().report("--restore", code=code)

    def deployment(self, kind, *name):
        if kind == "deployments":
            label = "app.kubernetes.io/component=answer-model"
            self.assertEqual(("-l", label), name)
            rows = [{"spec": {"replicas": n}} for n in self.replicas]
            return {"items": rows}
        [name] = name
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
        for fault in (self.ollama.fault, ValueError("model HTTP failure")):
            with self.subTest(fault=fault):
                self.file.unlink(missing_ok=True)
                self.ollama.questions, self.ollama.failure = 0, 3
                self.ollama.fault = fault
                self.assertIn(str(fault), self.report(code=1))
                self.assertEqual("load " + ANSWER_MODEL, self.ollama.log[-1])
                self.assertEqual(1, len(json.loads(self.file.read_bytes())))
                self.assertIn("2 of 2", self.report())

    def test_the_answer_model_is_back_after_each_end(self):
        for end, error in (("stop", SystemExit), ("kill", Killed)):
            for stop_loading in ("", ANSWER_MODEL):
                with self.subTest(end=end, stop_loading=stop_loading):
                    self.file.unlink(missing_ok=True)
                    self.ollama.questions = 0
                    self.ollama.stop_loading = stop_loading
                    with (
                        patch.object(self.ollama, end, 3),
                        self.assertRaises(error) as ended,
                    ):
                        self.report()
                    self.assertFalse(ended.exception.args)
                    self.assertEqual(ANSWER_MODEL, self.ollama.loaded)
                    self.assertEqual(1, len(json.loads(self.file.read_text())))
        self.assertIn("2 of 2", self.report())
        self.assertEqual("load " + ANSWER_MODEL, self.ollama.log[-1])

    def test_the_way_back_is_tried_again(self):
        """The Pod may be starting, or a visitor has its only place."""
        failed = Mock(side_effect=subprocess.CalledProcessError(1, "kubectl"))
        lost = Mock(side_effect=IncompleteRead(b""))
        busy = {ANSWER_MODEL: (503, {"error": "server busy"})}
        for target, name, fault, reason in (
            (self, "deployment", failed, "CalledProcessError"),
            (self, "peers", [], "ValueError"),
            (self.ollama, "send", lost, "IncompleteRead"),
            (self.ollama, "models", {}, f"needs {ANSWER_MODEL}"),
            (self.ollama, "refused", busy, f"can't load {ANSWER_MODEL}"),
            (self.ollama, "status", 503, "can't say what is loaded"),
            (self.ollama, "chat", lambda _: {"done": True}, "isn't loaded"),
        ):
            with self.subTest(reason=reason):
                self.ollama.loaded = MODEL
                start = self.ollama.now
                broken = patch.object(target, name, fault)
                with broken:
                    error = self.restore(code=1)
                self.assertIn(reason, error)
                self.assertIn("The next search loads the answer", error)
                tried = self.ollama.now - start
                self.assertGreater(tried, 90)

                def repair(seconds):
                    self.ollama.now += seconds
                    broken.stop()

                broken.start()
                with patch.object(self.ollama, "sleep", repair):
                    self.assertEqual(BACK, self.restore())

    def test_a_model_that_does_not_load_ends_the_night(self):
        for reply in ((500, {"done": True}), (200, {"error": "no memory"})):
            with self.subTest(reply=reply):
                self.ollama.refused = {MODEL: reply}
                self.assertIn(f"can't load {MODEL}", self.report(code=1))
                self.assertEqual([], self.ollama.log)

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

    def test_nothing_starts_during_another_run_or_a_release(self):
        # A release and `install` hold the lock of the root until their end.
        self.ollama.loaded = MODEL
        with private_io.locked_directory(self.folder):
            self.assertIn("Try again later", self.night(code=1))
            self.assertIn("Another run", self.restore())
        self.assertEqual([], self.ollama.log)
        with private_io.locked_directory(self.root):
            self.assertIn("Try again later", self.report(code=1))
        self.assertEqual(["load " + ANSWER_MODEL], self.ollama.log)

        def read(config):
            # So `install` can't begin in the time after this.
            with self.assertRaises(BlockingIOError):
                with private_io.locked_directory(self.folder):
                    pass
            return checked_catalog(config)

        with patch.object(find_facts, "checked_catalog", read):
            self.assertIn("2 of 2", self.report())

    def test_the_night_ends_on_time(self):
        # A dataset needs two questions.
        with patch.object(find_facts, "MAX_SECONDS", 20):
            self.assertIn("1 of 2", self.report())
            self.assertEqual("load " + ANSWER_MODEL, self.ollama.log[-1])
            self.assertIn("2 of 2", self.report())

    def test_a_damaged_reply_waits_for_a_night_with_new_records(self):
        row = {"quote": "", "value": "", "states": "no"}
        part = json.dumps({"place": row})
        for reply in (CUT, "", "no JSON", "[]", "{}", part):
            for number in (1, 2):
                with self.subTest(reply=reply, number=number):
                    self.file.unlink(missing_ok=True)
                    self.ollama.questions = 0
                    self.ollama.damaged = {number: reply}
                    self.assertIn("1 of 2", self.report())
                    found = [bool(self.found(key)) for key in (GAPS, LONG)]
                    self.assertEqual([False, True], sorted(found))
                    # This alone isn't worth a change of the models.
                    self.ollama.log.clear()
                    self.assertIn("1 of 2", self.report())
                    self.assertEqual([], self.ollama.log)
                    [bad] = [
                        key
                        for key, row in json.loads(
                            self.file.read_text()
                        ).items()
                        if row == find_facts.NO_REPLY
                    ]
                    self.file.write_text(
                        json.dumps({bad: find_facts.NO_REPLY})
                    )
                    self.assertIn("2 of 2", self.report())

    def test_nothing_found_is_an_answer(self):
        reply = self.ollama.reply
        with patch.object(
            self.ollama, "reply", lambda x: reply(x).replace("yes", "no")
        ):
            self.assertIn("2 of 2", self.report())
        self.assertIn("2 of 2", self.report())
        self.assertEqual(2, self.ollama.questions)

    def test_a_full_disk_keeps_the_answers_from_before(self):
        self.report()
        [first, _] = json.loads(self.file.read_text()).items()
        self.file.write_text(json.dumps(dict([first])))
        full = OSError(errno.ENOSPC, "No space left on device")
        # The first file is written before the first question.
        for writes in ([full], [None, None, full]):
            with self.subTest(writes=len(writes)):
                with patch.object(os, "fsync", side_effect=writes):
                    self.assertIn("No space left", self.report(code=1))
                rows = json.loads(self.file.read_text())
                self.assertEqual(dict([first]), rows)
                self.assertEqual([self.file], list(self.folder.iterdir()))
        self.assertIn("2 of 2", self.report())

    def test_a_kill_during_a_save_leaves_nothing_behind(self):
        (self.folder / f".record-{'0' * 32}").write_text("half of a file")
        self.report()
        self.assertEqual([self.file], list(self.folder.iterdir()))

    def test_datasets_can_share_a_question(self):
        one = {**RECORDS[1], "resources": []}
        with patch.dict(FILES, clear=True):
            self.catalog(one, {**one, "id": LONG, "name": "another-stream"})
        self.assertIn("2 of 2", self.report())
        self.assertEqual(2, self.ollama.questions)
        self.assertEqual(self.found(GAPS), self.found(LONG))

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
        with patch.dict(self.ollama.models):
            del self.ollama.models[ANSWER_MODEL]
            self.assertIn(f"needs {ANSWER_MODEL}", self.night())
        for setting, self.replicas in (
            ("ANSWER_CPU", [1]),
            ("ANSWER_ADDRESS", []),
            ("LITERAL_SEARCH", [0]),
        ):
            if not any(self.replicas):
                self.peers.clear()
            self.env = [{"name": "SEARCH_API_" + setting, "value": "1"}]
            self.assertIn("no answer model runs on a card", self.report())
        self.assertEqual([], self.ollama.log)
        self.assertFalse(self.file.exists())

    def test_a_pod_that_is_not_ready_is_an_error(self):
        self.peers.clear()
        self.assertNotIn("needs", self.night(code=1))

    def test_a_failure_of_kubectl_is_an_error(self):
        failure = subprocess.CalledProcessError(1, "kubectl")
        with patch.object(self, "deployment", side_effect=failure):
            self.assertIn("kubectl", self.night(code=1))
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

    def test_each_command_asks_in_the_namespace_of_its_site(self):
        folder = self.root / "bin"
        folder.mkdir()
        asked = folder / "asked"
        kubectl = folder / "kubectl"
        kubectl.write_text(
            f'#!/bin/sh\necho "$4" >> {asked}\necho \'{{"items": []}}\'\n'
        )
        kubectl.chmod(0o700)
        site = {"SITE_NAMESPACE": "library", "DEPOSITAR_SITE": ""}
        config = json.loads(self.config.read_text())
        key = str(private_text(self.root / "key", "a" * 64))
        config |= {"environment": site, "kubeconfig": "/own", "api_key": key}
        save(self.config, config)
        launcher = repository_root() / "scripts/depositarai.py"
        for options in (
            ["find-facts"],
            ["find-facts", "--restore"],
            ["catalog-report"],
        ):
            with self.subTest(options=options):
                asked.unlink(missing_ok=True)
                subprocess.run(
                    [sys.executable, "-I", "-B", launcher]
                    + [*options, self.config],
                    env={"PATH": f"{folder}:{os.environ['PATH']}"},
                    capture_output=True,
                    timeout=60,
                )
                self.assertEqual({"library"}, set(asked.read_text().split()))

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

    def test_systemd_waits_for_the_last_question_and_the_way_back(self):
        folder = repository_root() / "deploy/systemd"
        text = (
            folder / "depositarai-k3s-find-facts.service.example"
        ).read_text()
        [start] = re.findall(r"^ExecStart=(.+)$", text, re.MULTILINE)
        [end] = re.findall(r"^ExecStopPost=(.+)$", text, re.MULTILINE)
        self.assertEqual(
            start.replace("find-facts", "find-facts --restore"), end
        )
        [start, end] = [
            int(minutes) * 60
            for minutes in re.findall(r"^Timeout.+Sec=(\d+)min", text, re.M)
        ]
        # The last dataset can need this twice: the look at the models, the
        # pause, a load and a question.
        look, question, kubectl = 5, 90, 60
        load, pause = find_facts.LOAD_SECONDS, find_facts.PAUSE_SECONDS
        once = find_facts.GAP_SECONDS + look + pause + load + question
        self.assertGreater(start, find_facts.MAX_SECONDS + 2 * once)
        last_try = kubectl + look + load + look
        self.assertGreater(end, find_facts.RESTORE_SECONDS + last_try)
