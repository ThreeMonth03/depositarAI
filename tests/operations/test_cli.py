"""Native CLI startup and selected-command dependency boundaries."""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from depositarai.api.conversation.engine import _QUEUE_CAUSES
from depositarai.api.conversation.planning import PlannerRetry
from depositarai.api.shared.backend_contract import BackendTimeout
from depositarai.operations import cli
from depositarai.operations.deployment import request
from depositarai.operations.shared.paths import repository_root
from depositarai.query_text import message_refusal
from tests.support.handbook import commands_under

from .documents.operator_identity import ROOT_CASES, root_identity

ROOT = repository_root()
LAUNCHER = ROOT / "scripts/depositarai.py"
EXISTING = str(Path(__file__).resolve())
FIXTURES = Path(__file__).resolve().with_name("fixtures")
CLI_PROBE = FIXTURES / "cli_startup.py"
SLOW_SEARCH_PROGRAMS = FIXTURES / "slow_search_programs.sh"


def test_python_below_3_12_gets_a_version_error(monkeypatch):
    # Python 3.9 fails in the first line that it can't evaluate.
    monkeypatch.setattr(cli, "import_module", Mock(side_effect=TypeError))
    with pytest.raises(TypeError):
        cli.main(["site"])
    monkeypatch.setattr(sys, "version_info", (3, 9, 25, "final", 0))
    with pytest.raises(SystemExit) as stopped:
        cli.main(["site"])
    assert "site needs Python 3.12 or newer" in str(stopped.value)
    assert '"Set the names"' in str(stopped.value)


def test_alarm_counts_the_plain_results_by_cause():
    turn = {"event": "turn", "source": "api"}
    rows = [
        # The site found no place for this one, so there was no result.
        {"event": "conversation_degraded", "cause": "busy"},
        turn | {"status": "degraded", "cause": "waited too long"},
        turn | {"status": "ok", "cause": "unreadable reply"},
    ]
    for suffix in ("", ".zh-TW"):
        guide = ROOT / f"docs/guide/operations/alarms{suffix}.md"
        script = next(
            block
            for block in guide.read_text().split("```")[1::2]
            if ".cause" in block
        )
        result = subprocess.run(
            ["bash", "-c", "jq " + script.split("jq ", 1)[1]],
            input="plain text\n" + "\n".join(map(json.dumps, rows)),
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        assert result.stdout.split() == ["1", "waited", "too", "long"]


def test_slow_search_keeps_the_incomplete_log_status():
    for suffix in ("", ".zh-TW"):
        guide = ROOT / f"docs/guide/operations/alarms{suffix}.md"
        script = next(
            block.split("\n", 1)[1]
            for block in guide.read_text().split("```")[1::2]
            if "timing_ms, model_calls" in block
        )
        assert "kubectl" not in script
        result = subprocess.run(
            ["bash", "-c", "python3() { echo '{}'; return 1; }\n" + script],
            env={
                "PATH": os.environ["PATH"],
                "request_id": "a" * 32,
                "SITE_NAMESPACE": "library",
                "from_utc": "2027-01-20T08:00:00Z",
            },
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 1


def test_request_skips_a_cut_line_without_joining_the_next_record():
    key = "a" * 32
    first = json.dumps({"request_id": key, "event": "turn"}).encode()
    last = json.dumps({"request_id": key, "event": "request"}).encode()
    cut = first[:-1]
    for tail, expected in (
        (cut, ["turn"]),
        (cut + last + b"\n" + first, ["turn", "turn"]),
    ):
        stream = io.BytesIO(first + b"\n" + tail)
        report = request._read(key, (("", line) for line in stream))
        assert [row["event"] for row in report["events"]] == expected


def test_request_reads_the_selected_api_and_reports_missing_logs(capsys):
    key = "a" * 32
    selector = {
        "app.kubernetes.io/name": "depositarai",
        "app.kubernetes.io/component": "conversation-api",
        "depositarai-catalog-slot": "b" * 16,
    }

    def pod(name, component, slot):
        labels = {
            **selector,
            "app.kubernetes.io/component": component,
            "depositarai-catalog-slot": slot,
        }
        return {"metadata": {"name": name, "labels": labels}, "status": {}}

    def run(args, **kwargs):
        assert args[:3] == ["kubectl", "--namespace", "library"]
        if args[3:5] == ["get", "service"]:
            data = {"spec": {"selector": selector}}
        elif args[3:5] == ["get", "pods"]:
            data = {
                "items": [
                    pod("old", "conversation-api", "seed"),
                    pod("new", "conversation-api", "b" * 16),
                    pod("web", "web", "seed"),
                ]
            }
        else:
            assert args[3] == "logs"
            assert "--since-time=2027-01-20T08:00:00Z" in args
            if "pod/web" in args:
                raise subprocess.CalledProcessError(1, args, stderr=b"private")
            assert "pod/new" in args
            data = {
                "request_id": key,
                "event": "turn",
                "source": "api",
                "status": "degraded",
                "has_search": True,
                "question_raw": "private",
            }
        return Mock(stdout=json.dumps(data).encode())

    with patch("subprocess.run", run):
        code = cli.main(
            [
                "request",
                key[:12],
                "--namespace",
                "library",
                "--since-time",
                "2027-01-20T08:00:00Z",
            ]
        )
    result = capsys.readouterr()
    assert code != 0
    assert "private" not in result.out + result.err
    assert "web" in result.err and "public-edge" in result.err
    (event,) = json.loads(result.out)["events"]
    assert event["job"] == "conversation-api"
    assert event["has_search"] is True


class CLIStartupTests(unittest.TestCase):
    def test_module_runs_the_same_commands_as_the_launcher(self):
        for command in (["--help"], ["install", "--help"], ["unknown"]):
            with self.subTest(command=command):
                result = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        "-m",
                        "depositarai.operations.cli",
                        *command,
                    ],
                    cwd=ROOT,
                    env={**os.environ, "PYTHONPATH": "src"},
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                if command == ["unknown"]:
                    self.assertEqual(2, result.returncode)
                    self.assertIn("invalid choice", result.stderr)
                else:
                    self.assertEqual(0, result.returncode, result.stderr)
                    self.assertIn("usage:", result.stdout)
                    self.assertIn("install", result.stdout)

    def test_launcher_help_leaves_checkout_without_bytecode(self):
        checkout = Path(self.enterContext(tempfile.TemporaryDirectory()))
        scripts = checkout / "scripts"
        scripts.mkdir()
        launcher = shutil.copy(LAUNCHER, scripts)
        shutil.copytree(
            ROOT / "src/depositarai",
            checkout / "src/depositarai",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        for command in ([], ["edge-tls"]):
            with self.subTest(command=command):
                # Isolate Python from parent environment settings.
                result = subprocess.run(
                    [sys.executable, "-I", "-S", launcher, *command, "--help"],
                    cwd=checkout,
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn("usage:", result.stdout)
                self.assertEqual([], list(checkout.rglob("__pycache__")))

    def run_isolated(self, scenario, *arguments):
        with tempfile.TemporaryDirectory(
            prefix="depositar-cli-startup-"
        ) as cwd:
            result = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    "-B",
                    str(CLI_PROBE),
                    str(repository_root()),
                    scenario,
                    *arguments,
                ],
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("", result.stderr)
        return json.loads(result.stdout)

    def test_importing_cli_does_not_load_operator_implementations(self):
        report = self.run_isolated("import_cli")
        self.assertEqual(
            [
                "depositarai",
                "depositarai.operations",
                "depositarai.operations.cli",
            ],
            report,
        )

    def test_native_help_and_argument_errors_load_only_the_cli_owner(self):
        for arguments, expected_code in (
            (["--help"], 0),
            ([], 2),
            (["unknown"], 2),
            (["recover-public-entry"], 2),
            (["up-private"], 2),
            (["notice", "show"], 2),
            (["stage-catalog"], 2),
            (["profile-resources", "derive"], 2),
            (["--", "edge-tls"], 2),
        ):
            with self.subTest(arguments=arguments):
                report = self.run_isolated("launcher_help", *arguments)
                self.assertEqual(expected_code, report["code"])
                self.assertEqual(
                    [
                        "depositarai",
                        "depositarai.operations",
                        "depositarai.operations.cli",
                    ],
                    report["loaded"],
                )
                if expected_code == 0:
                    self.assertIn("usage: depositarai.py", report["out"])
                    self.assertIn("profile-resources", report["out"])
                    self.assertEqual("", report["err"])
                else:
                    self.assertEqual("", report["out"])
                    self.assertIn("usage: depositarai.py", report["err"])

    def test_a_command_with_its_own_options_explains_them(self):
        from depositarai.operations import cli

        for command in cli.MODULES:
            with self.subTest(command=command):
                output = subprocess.check_output(
                    [sys.executable, "-I", "-B", LAUNCHER, command, "--help"],
                    text=True,
                )
                usage = f"usage: depositarai.py {command} "
                self.assertEqual(usage, output[: len(usage)])

    def test_operator_help_explains_actions_and_environment(self):
        for command, terms in (
            (
                "k3s-refresh",
                (
                    "interrupted",
                    "last switch",
                    "source",
                    "next refresh",
                    "preflight",
                    "scheduled",
                    "namespace",
                    "CKAN site",
                ),
            ),
            (
                "entry",
                (
                    "asks for it",
                    "quotas",
                    "KUBECONFIG",
                    "HELM_RELEASE",
                    "SITE_NAMESPACE",
                    "REFRESH_ROOT",
                ),
            ),
            (
                "install",
                (
                    "install nothing",
                    "KUBECONFIG",
                    "SITE_NAMESPACE",
                    "HELM_RELEASE",
                    "DEPOSITAR_SITE",
                    "K3S_IMAGE_STORE",
                ),
            ),
        ):
            with self.subTest(command=command):
                output = subprocess.check_output(
                    [sys.executable, "-I", "-B", LAUNCHER, command, "--help"],
                    text=True,
                )
                for term in terms:
                    self.assertIn(term, output)

    def test_request_reads_pod_files_with_split_records(self):
        key = "a" * 32
        stamp = "2026-12-26T00:00:00Z"
        lines = (
            f'{stamp} stdout P {{"request_id":"{key}",\n'
            f'{stamp} stderr F {{"request_id":"{key}","event":"first"}}\n'
            f'{stamp} stdout F "event":"second"}}\n'
        )
        result = subprocess.run(
            [sys.executable, "-I", "-B", LAUNCHER, "request", key],
            input=lines,
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(
            json.loads(result.stdout)["events"],
            [{"event": "first"}, {"event": "second"}],
        )

    def test_request_finds_the_same_id_without_printing_question_text(self):
        prefix = "0123456789ab"
        full = prefix + "c" * 20
        rows = [
            {
                "request_id": full,
                "event": "request",
                "status": 503,
                "upstream_request_id": "e" * 32,
                "pod": "private",
                "duration_ms": 123.4,
            },
            {
                "request_id": full,
                "event": "turn",
                "source": "api",
                "question_analysis": "private",
                "input_kind": "text",
                "scope_verdict": "out_of_scope",
                "second_opinion": "data",
                "scope_override": False,
                "plan_action": "new_search",
                "has_search": False,
                "status": "unavailable",
                "timing_ms": {
                    "queue": 1.5,
                    "private text": 2,
                    "search": "private",
                    "total": True,
                },
                "model_calls": {
                    "planner": {
                        "attempts": 2,
                        "queue_ms": 0,
                        "service_ms": 42.5,
                        "note": "private",
                    },
                    "private role": {"attempts": 1},
                    "other": {"service_ms": {"note": "private"}},
                },
            },
            {
                "request_id": full,
                "event": "conversation_failed",
                "stage": "eligibility_unavailable",
                "reason": "please find my records",
                "cause": "請幫我找這些資料。",
                "step": "lookup.v2-1",
                "kind": "private Text",
            },
            {"request_id": "e" * 32, "event": "request", "status": 200},
        ]
        for key in (prefix, full):
            lines = "plain text\n" + "\n".join(map(json.dumps, rows))
            result = subprocess.run(
                [sys.executable, "-I", "-B", LAUNCHER, "request", key],
                input=lines,
                text=True,
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(result.returncode, 0)
            self.assertNotIn("private", result.stdout)
            found = json.loads(result.stdout)
            self.assertEqual(found["request_id"], full)
            self.assertEqual(
                found["events"],
                [
                    {
                        "event": "request",
                        "status": 503,
                        "upstream_request_id": "e" * 32,
                        "duration_ms": 123.4,
                    },
                    {
                        "event": "turn",
                        "source": "api",
                        "status": "unavailable",
                        "input_kind": "text",
                        "scope_verdict": "out_of_scope",
                        "second_opinion": "data",
                        "scope_override": False,
                        "plan_action": "new_search",
                        "has_search": False,
                        "timing_ms": {"queue": 1.5},
                        "model_calls": {
                            "planner": {
                                "attempts": 2,
                                "queue_ms": 0,
                                "service_ms": 42.5,
                            }
                        },
                    },
                    {
                        "event": "conversation_failed",
                        "stage": "eligibility_unavailable",
                        "reason": "hidden, see the log",
                        "cause": "hidden, see the log",
                        "step": "lookup.v2-1",
                        "kind": "hidden, see the log",
                    },
                ],
            )
        missing = subprocess.run(
            [sys.executable, "-I", "-B", LAUNCHER, "request", "d" * 12],
            input=lines,
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(missing.returncode, 2)
        self.assertEqual(json.loads(missing.stdout), {"status": "unknown"})
        rows.append({"request_id": prefix + "a" * 20, "event": "request"})
        result = subprocess.run(
            [sys.executable, "-I", "-B", LAUNCHER, "request", prefix],
            input="\n".join(map(json.dumps, rows)),
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout), {"status": "ambiguous"})

    def read_event(self, **fields: object):
        output = subprocess.check_output(
            [sys.executable, "-I", "-B", LAUNCHER, "request", "a" * 32],
            input=json.dumps({"request_id": "a" * 32, **fields}),
            text=True,
            timeout=10,
        )
        [event] = json.loads(output)["events"]
        return event

    def test_request_shows_each_reason_that_the_program_writes(self):
        reasons = {*_QUEUE_CAUSES, *PlannerRetry, "unusable count"} | {
            message_refusal({"query": text})
            for text in ("雨" * 513, "???", "雨\u202e量")
        }
        self.assertEqual(request._REASONS, reasons)
        for field, value in (
            *(("cause", str(reason)) for reason in reasons),
            ("cause", BackendTimeout.__name__),
            ("kind", TimeoutError.__name__),
        ):
            with self.subTest(value=value):
                self.assertEqual(
                    {field: value}, self.read_event(**{field: value})
                )
        self.assertEqual(
            {"reason": "hidden, see the log"}, self.read_event(reason="Smith")
        )

    def test_request_describes_an_empty_list_without_its_filters(self):
        turn = {
            "has_search": True,
            "dataset_ids": [],
            "relevant_count": 0,
            "applied_conditions": {
                "time": {"start": "private", "end": None},
                "place": None,
                "publisher": {"include": ["private"]},
            },
            "planner_retry_reason": "topic from elsewhere",
        }
        self.assertEqual(
            {
                "has_search": True,
                "applied_conditions": ["time", "publisher"],
                "dataset_count": 0,
                "relevant_count": 0,
                "planner_retry_reason": "topic from elsewhere",
            },
            self.read_event(**turn),
        )
        self.assertNotIn(
            "dataset_count", self.read_event(**(turn | {"has_search": False}))
        )
        failed = ["rerank_unavailable", "Private words", ["nested"]]
        self.assertEqual(
            {"warnings": ["rerank_unavailable", "hidden, see the log"]},
            self.read_event(warnings=failed),
        )
        self.assertEqual({}, self.read_event(warnings=[]))
        summary = {"outcome": "none", "sentence_counts": {"number": 2}}
        self.assertEqual(summary, self.read_event(**summary))

    def test_slow_search_commands_read_the_serving_api(self):
        for page, heading in (
            ("alarms.md", "If one search was slow"),
            ("alarms.zh-TW.md", "單次搜尋太慢時"),
        ):
            commands = commands_under(page, heading)
            for slot in ("seed", "first", "a" * 16):
                api = "conversation-api"
                if len(slot) == 16:
                    api += "-" + slot
                result = subprocess.run(
                    ["bash", "-eu", "-o", "pipefail", "-c", commands],
                    cwd=ROOT,
                    env={
                        **os.environ,
                        "python": sys.executable,
                        "slot": slot,
                        "api": api,
                        "request_id": "a" * 32,
                        "SITE_NAMESPACE": "library",
                        "BASH_ENV": str(SLOW_SEARCH_PROGRAMS),
                        "from_utc": "2026-01-01T00:00:00Z",
                    },
                    capture_output=True,
                    text=True,
                    check=True,
                    timeout=10,
                )
                self.assertEqual(
                    json.loads(result.stdout),
                    {
                        "timing_ms": {"queue": 1},
                        "model_calls": {"planner": {"attempts": 2}},
                    },
                )

    def test_previous_stage_command_uses_the_same_error_dispatch(self):
        options = cli.parser().parse_args(["sync", "--state-root", "/state"])
        self.assertEqual("stage-catalog", options.command)

    def test_the_refresh_works_on_the_site_that_its_settings_name(self):
        """Its modules read these variables once, while they load."""
        variables = {
            "SITE_NAMESPACE": "library",
            "DEPOSITAR_SITE": json.dumps({"id": "library"}),
        }
        settings = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings /= "settings.json"
        seen = []

        def load(_module):
            seen.append({name: os.environ.get(name) for name in variables})
            return Mock()

        # Root can start the command, so a file can't choose its programs.
        more = {**variables, "PATH": "/tmp/x", "PYTHONPATH": "/tmp/x"}
        for text, expected in (
            (json.dumps({"environment": variables}), variables),
            (json.dumps({"environment": more}), variables),
            # Our own site needs no names, and the command itself complains
            # about settings that it can't read.
            ("{}", dict.fromkeys(variables)),
            ("[]", dict.fromkeys(variables)),
            ("no JSON", dict.fromkeys(variables)),
        ):
            settings.write_text(text)
            with (
                self.subTest(text=text),
                patch.dict(os.environ),
                patch.object(cli, "import_module", side_effect=load),
            ):
                for name in variables:
                    os.environ.pop(name, None)
                cli.main(["k3s-refresh", str(settings), "--preflight"])
                self.assertEqual(expected, seen[-1])

    def test_a_dataset_name_cannot_supply_the_site_settings(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = root / "settings.json"
        settings.write_text("{}")
        name = root / "dataset"
        name.write_text(
            json.dumps(
                {
                    "environment": {
                        "SITE_NAMESPACE": "other",
                        "DEPOSITAR_SITE": "",
                    }
                }
            )
        )
        with (
            patch.dict(os.environ, SITE_NAMESPACE="library"),
            patch.object(cli, "import_module", return_value=Mock()),
        ):
            cli.main(
                [
                    "withdrawals",
                    str(settings),
                    "add",
                    "--dataset-name",
                    str(name),
                ]
            )
            self.assertEqual("library", os.environ["SITE_NAMESPACE"])

    def test_the_launcher_takes_only_the_site_from_the_settings(self):
        """The first program of the check says what the command gave it."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        programs = root / "programs"
        programs.mkdir()
        kubectl, seen = programs / "kubectl", root / "seen"
        kubectl.write_text(
            f'#!/bin/sh\nprintf \'%s\\n\' "$4" "$DEPOSITAR_SITE" "$PATH" '
            f'"$PYTHONPATH" > {seen}\nexit 1\n'
        )
        kubectl.chmod(0o755)
        for name in ("key", "ca"):
            (root / name).write_text("a" * 64)
            (root / name).chmod(0o600)
        built_in = ROOT / "src/depositarai/site.json"
        site = json.loads(built_in.read_text())
        site["address"] = "https://library.example.org"
        named = {"SITE_NAMESPACE": "library", "DEPOSITAR_SITE": ""}
        evil = {"PATH": str(root), "PYTHONPATH": str(root)}
        path = f"{programs}:{os.defpath}"

        def check(environment):
            settings = {
                "environment": environment,
                "root": str(root),
                "kubeconfig": "fixture",
                "api_key": str(root / "key"),
                "ca": str(root / "ca"),
                "embedding": {},
            }
            (root / "settings.json").write_text(json.dumps(settings))
            seen.unlink(missing_ok=True)
            command = [sys.executable, "-I", "-B", LAUNCHER, "k3s-refresh"]
            return subprocess.run(
                [*command, root / "settings.json", "--preflight"],
                env={"PATH": path, "PYTHONPATH": "kept"},
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )

        for address in ("", json.dumps(site)):
            with self.subTest(address=address):
                result = check(named | {"DEPOSITAR_SITE": address} | evil)
                self.assertIn('"stage": "certificates"', result.stdout)
                self.assertEqual(
                    ["library", address, path, "kept"],
                    seen.read_text().splitlines(),
                )
        for name, value in (
            ("SITE_NAMESPACE", "library --all"),
            ("SITE_NAMESPACE", ["library"]),
            ("SITE_NAMESPACE", None),
            ("DEPOSITAR_SITE", "library"),
            ("DEPOSITAR_SITE", "{}\n"),
        ):
            with self.subTest(name=name, value=value):
                result = check(named | {name: value})
                self.assertIn(f"have a wrong {name}", result.stderr)
                self.assertFalse(seen.exists())

    def test_importing_launcher_does_not_expose_a_second_cli_interface(self):
        report = self.run_isolated("import_launcher")
        self.assertEqual({"exposed": [], "loaded": []}, report)

    def test_unhandled_errors_still_propagate_without_a_failure_report(self):
        for metadata in ("ordinary", "standard", "catalog", "raising"):
            with self.subTest(metadata=metadata):
                report = self.run_isolated("unhandled_error", metadata)
                self.assertEqual(
                    {
                        "raised": True,
                        "out": "",
                        "err": "",
                        "metadata_reads": [],
                    },
                    report,
                )

    def test_foreign_error_metadata_cannot_break_or_forge_safe_diagnostics(
        self,
    ):
        for metadata in ("hostile", "list", "none", "forged"):
            with self.subTest(metadata=metadata):
                report = self.run_isolated("foreign_error", metadata)
                self.assertEqual(
                    {
                        "code": 1,
                        "out": "",
                        "err": {
                            "schema_version": 1,
                            "status": "failed",
                            "code": "product_operation_failed",
                            "error_type": "ForeignError",
                            "active_changed": False,
                        },
                    },
                    report,
                )


def test_profile_run_explains_each_option(capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.main(["profile-resources", "run", "--help"])
    assert stopped.value.code == 0
    help_text = " ".join(capsys.readouterr().out.lower().split())
    for phrase in (
        "catalog bundle",
        "private folder",
        "plan from prepare",
        "per run",
        "failed files",
    ):
        assert phrase in help_text


def test_profile_state_path_explains_the_rejection(tmp_path, capsys):
    folder = tmp_path / "folder"
    folder.mkdir()
    link = tmp_path / "link"
    link.symlink_to(folder)
    (folder / ".git").mkdir()
    for path, reason in (
        ("private", "absolute"),
        (link, "symbolic links"),
        (folder / "..", ".."),
        (folder / ".git", ".git"),
        (folder / "state", "repository"),
    ):
        args = [
            "profile-resources",
            "status",
            "--state-root",
            str(path),
            "--expected-plan-sha256",
            "a" * 64,
        ]
        assert cli.main(args) == 1
        failure = json.loads(capsys.readouterr().err)
        assert failure["error_code"] == "document_state_path_invalid"
        assert reason in failure["error_description"]
        assert str(path) not in failure["error_description"]


def test_derive_explains_an_invalid_source_path(capsys):
    with patch("depositarai.operations.documents.extractor.operator_ids"):
        assert (
            cli.main(
                [
                    "profile-resources",
                    "derive",
                    "--source-bundle",
                    "relative",
                    "--source-state-root",
                    "state",
                    "--expected-source-plan-sha256",
                    "a" * 64,
                    "--bundle",
                    "target",
                    "--state-root",
                    "new",
                    "--expected-plan-sha256",
                    "b" * 64,
                ]
            )
            == 1
        )
    failure = json.loads(capsys.readouterr().err)
    assert failure["error_code"] == "document_derivation_state_invalid"
    assert "absolute" in failure["error_description"]


class ResourceBatchCLITests(unittest.TestCase):
    def test_root_run_is_rejected_before_state_or_resource_operations(self):
        from unittest.mock import patch

        from depositarai.operations import cli
        from depositarai.operations.documents import batches, extractor, source

        for case in ROOT_CASES:
            output, errors = io.StringIO(), io.StringIO()
            with (
                self.subTest(case=case),
                root_identity(case),
                patch.object(batches, "_state") as state,
                patch.object(extractor, "build_image") as build,
                patch.object(source, "acquire") as acquire,
                patch.object(cli, "_sync_report") as runtime,
                redirect_stdout(output),
                redirect_stderr(errors),
            ):
                code = cli.main(
                    [
                        "profile-resources",
                        "run",
                        "--bundle",
                        "/private/never-read-bundle",
                        "--state-root",
                        "/private/never-read-state",
                        "--expected-plan-sha256",
                        "a" * 64,
                    ]
                )
            self.assertEqual(1, code)
            self.assertEqual("", output.getvalue())
            self.assertEqual(
                {
                    "schema_version": 1,
                    "status": "failed",
                    "code": "product_operation_failed",
                    "error_type": "ExtractorError",
                    "active_changed": False,
                    "error_code": (
                        "document_extractor_operator_must_be_nonroot"
                    ),
                },
                json.loads(errors.getvalue()),
            )
            for operation in (state, build, acquire, runtime):
                operation.assert_not_called()
            self.assertNotIn("/private/", errors.getvalue())

    def test_extractor_diagnostic_is_limited_to_exact_type_command_and_code(
        self,
    ):
        from depositarai.operations import cli
        from depositarai.operations.documents import extractor

        class OtherExtractorError(extractor.ExtractorError):
            pass

        code = "document_extractor_operator_must_be_nonroot"
        self.assertEqual(
            code,
            cli._operator_error_code(
                extractor.ExtractorError(code), "profile-resources"
            ),
        )
        for error, command in (
            (OtherExtractorError(code), "profile-resources"),
            (
                extractor.ExtractorError("/private/resource token=secret"),
                "profile-resources",
            ),
            (extractor.ExtractorError(code), "stage-catalog"),
        ):
            with self.subTest(error=type(error).__name__, command=command):
                self.assertIsNone(cli._operator_error_code(error, command))

    def invoke(self, arguments, action, result, *, owner=None):
        from unittest.mock import patch

        from depositarai.operations import cli
        from depositarai.operations.documents import batches

        owner = batches if owner is None else owner
        output = io.StringIO()
        with (
            patch.object(owner, action, return_value=result) as called,
            patch.object(
                cli, "_sync_report", side_effect=AssertionError("runtime")
            ),
            redirect_stdout(output),
        ):
            code = cli.main(["profile-resources", *arguments])
        self.assertEqual(result, json.loads(output.getvalue()))
        return code, called

    def test_prepare_is_config_free_and_forwards_explicit_selection_policy(
        self,
    ):
        from depositarai.operations import cli

        code, called = self.invoke(
            [
                "prepare",
                "--bundle",
                "/private/bundle",
                "--expected-manifest-sha256",
                "a" * 64,
                "--state-root",
                "/private/profiles",
                "--resource-id-file",
                "/private/selection.json",
                "--encoding",
                "cp950",
                "--header-policy",
                "absent",
            ],
            "prepare",
            {"status": "prepared", "plan_sha256": "b" * 64},
        )
        self.assertEqual(0, code)
        called.assert_called_once_with(
            Path("/private/bundle"),
            "a" * 64,
            Path("/private/profiles"),
            Path("/private/selection.json"),
            encoding="cp950",
            header_policy="absent",
            source_root=cli.ROOT,
        )

    def test_run_distinguishes_checkpoint_completion_and_partial_outcomes(
        self,
    ):
        from depositarai.operations import cli

        for status, expected in (
            ("checkpoint", 2),
            ("completed", 0),
            ("partial", 1),
        ):
            with self.subTest(status=status):
                code, called = self.invoke(
                    [
                        "run",
                        "--bundle",
                        "/private/bundle",
                        "--state-root",
                        "/private/profiles",
                        "--expected-plan-sha256",
                        "b" * 64,
                        "--max-resources",
                        "7",
                        "--retry-failed",
                    ],
                    "run",
                    {"status": status},
                )
                self.assertEqual(expected, code)
                called.assert_called_once_with(
                    Path("/private/bundle"),
                    Path("/private/profiles"),
                    "b" * 64,
                    max_resources=7,
                    retry_failed=True,
                    source_root=cli.ROOT,
                )

    def test_status_does_not_start_processing_or_require_a_bundle(self):
        code, called = self.invoke(
            [
                "status",
                "--state-root",
                "/private/profiles",
                "--expected-plan-sha256",
                "b" * 64,
            ],
            "status",
            {"status": "checkpoint", "pending_count": 3},
        )
        self.assertEqual(0, code)
        called.assert_called_once_with(Path("/private/profiles"), "b" * 64)

    def test_derive_forwards_frozen_identities_and_limits_without_config(self):
        from depositarai.operations import cli
        from depositarai.operations.documents import derivation

        arguments = [
            "derive",
            "--source-bundle",
            "/private/source-bundle",
            "--source-state-root",
            "/private/source-profiles",
            "--expected-source-plan-sha256",
            "a" * 64,
            "--bundle",
            "/private/target-bundle",
            "--state-root",
            "/private/target-profiles",
            "--expected-plan-sha256",
            "b" * 64,
            "--max-resources",
            "7",
            "--max-bytes",
            "4096",
            "--wall-seconds",
            "60",
        ]
        for status, expected in (
            ("checkpoint", 2),
            ("completed", 0),
            ("partial", 1),
        ):
            with self.subTest(status=status):
                code, called = self.invoke(
                    arguments,
                    "derive",
                    {"status": status},
                    owner=derivation,
                )
                self.assertEqual(expected, code)
                called.assert_called_once_with(
                    Path("/private/source-bundle"),
                    Path("/private/source-profiles"),
                    "a" * 64,
                    Path("/private/target-bundle"),
                    Path("/private/target-profiles"),
                    "b" * 64,
                    max_resources=7,
                    max_bytes=4096,
                    wall_seconds=60,
                    source_root=cli.ROOT,
                )

    def test_derivation_failure_exposes_only_a_closed_diagnostic(self):
        from unittest.mock import patch

        from depositarai.operations import cli
        from depositarai.operations.documents import derivation

        output, errors = io.StringIO(), io.StringIO()
        with (
            patch.object(
                cli,
                "_profile_report",
                side_effect=derivation.DerivationError(
                    "document_derivation_cache_invalid"
                ),
            ),
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            code = cli.main(
                [
                    "profile-resources",
                    "derive",
                    "--source-bundle",
                    "/private/source-bundle",
                    "--source-state-root",
                    "/private/source-profiles",
                    "--expected-source-plan-sha256",
                    "a" * 64,
                    "--bundle",
                    "/private/target-bundle",
                    "--state-root",
                    "/private/target-profiles",
                    "--expected-plan-sha256",
                    "b" * 64,
                ]
            )
        self.assertEqual(1, code)
        self.assertEqual("", output.getvalue())
        report = json.loads(errors.getvalue())
        self.assertEqual(
            "document_derivation_cache_invalid", report["error_code"]
        )
        self.assertFalse(report["active_changed"])
        self.assertNotIn("/private/", errors.getvalue())

    def test_individual_profiles_are_refused_before_reading_paths(self):
        with (
            patch.object(Path, "stat") as stat,
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as stopped,
        ):
            cli.main(
                [
                    "stage-catalog",
                    "--state-root",
                    "/state",
                    "--profile-file",
                    EXISTING,
                ]
            )
        self.assertEqual(2, stopped.exception.code)
        stat.assert_not_called()

    def test_active_profiles_cannot_accompany_a_set(self):
        from depositarai.operations import cli

        arguments = ["stage-catalog", "--state-root", "/private/state"]
        arguments += ["--profile-set", EXISTING, "--carry-active-profiles"]
        with (
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as caught,
        ):
            cli.parser().parse_args(arguments)
        self.assertEqual(2, caught.exception.code)

    def assert_lifecycle_profile_dispatch(self, command, action, *options):
        from unittest.mock import patch

        from depositarai.operations import cli
        from depositarai.operations.metadata_sync import stage_catalog

        with (
            patch.object(
                stage_catalog, action, return_value={"status": "ready"}
            ) as run,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(
                0,
                cli.main(
                    [
                        command,
                        "--state-root",
                        "/private/state",
                        "--profile-set",
                        EXISTING,
                        *options,
                    ]
                ),
            )
        self.assertEqual(
            Path(EXISTING),
            run.call_args.kwargs["selection"].profile_set,
        )
        return run.call_args.kwargs["selection"]

    def test_profile_set_reaches_each_existing_lifecycle_owner(self):
        for command, action in (("stage-catalog", "sync_metadata"),):
            with self.subTest(command=command):
                self.assert_lifecycle_profile_dispatch(command, action)

    def test_profile_baseline_reaches_each_existing_lifecycle_owner(self):
        for command, action in (("stage-catalog", "sync_metadata"),):
            with self.subTest(command=command):
                forwarded = self.assert_lifecycle_profile_dispatch(
                    command,
                    action,
                    "--profile-baseline-bundle",
                    EXISTING,
                )
                self.assertEqual(
                    Path(EXISTING),
                    forwarded.profile_baseline_bundle,
                )

    def test_profile_baseline_requires_a_set_before_lifecycle_dispatch(self):
        from unittest.mock import patch

        from depositarai.operations import cli
        from depositarai.operations.metadata_sync import stage_catalog

        for command, action in (("stage-catalog", "sync_metadata"),):
            for selection in ([], ["--profile-file", EXISTING]):
                with (
                    self.subTest(command=command, selection=selection),
                    patch.object(stage_catalog, action) as run,
                    redirect_stderr(io.StringIO()),
                ):
                    with self.assertRaises(SystemExit) as caught:
                        cli.main(
                            [
                                command,
                                "--state-root",
                                "/private/state",
                                "--profile-baseline-bundle",
                                EXISTING,
                                *selection,
                            ]
                        )
                    self.assertEqual(2, caught.exception.code)
                    run.assert_not_called()


class OperatorErrorOwnerTests(unittest.TestCase):
    def owners(self):
        from depositarai.operations.documents import (
            batches,
            controller,
            derivation,
            extractor,
            sets,
        )
        from depositarai.operations.metadata_sync import errors

        return (
            (
                errors.ProductLifecycleError,
                "product_candidate_invalid",
                None,
            ),
            (
                extractor.ExtractorError,
                "document_extractor_operator_must_be_nonroot",
                "profile-resources",
            ),
            (
                controller.ProfileError,
                "document_state_busy",
                "profile-resources",
            ),
            (
                batches.BatchError,
                "document_batch_plan_changed",
                "profile-resources",
            ),
            (
                derivation.DerivationError,
                "document_derivation_identity_changed",
                "profile-resources",
            ),
            (
                sets.ProfileSetError,
                "document_profile_set_invalid",
                "stage-catalog",
            ),
        )

    def test_fixed_owners_keep_their_exact_class_and_command_boundaries(self):
        from depositarai.operations import cli

        for error_type, code, command in self.owners():
            with self.subTest(owner=error_type.__module__):
                for allowed in (
                    (command,) if command else ("notice", "stage-catalog")
                ):
                    self.assertEqual(
                        code,
                        cli._operator_error_code(error_type(code), allowed),
                    )
                if command:
                    self.assertIsNone(
                        cli._operator_error_code(error_type(code), "notice")
                    )

    def test_matching_module_and_name_or_inheritance_do_not_grant_ownership(
        self,
    ):
        from depositarai.operations import cli

        for error_type, code, command in self.owners():
            for base, owner in (
                (ValueError, error_type.__module__),
                (error_type, error_type.__module__),
                (error_type, "untrusted.fixture"),
            ):
                with self.subTest(
                    owner=error_type.__module__, base=base, claimed=owner
                ):
                    forged = type(
                        error_type.__name__, (base,), {"__module__": owner}
                    )
                    self.assertIsNone(
                        cli._operator_error_code(
                            forged(code), command or "notice"
                        )
                    )

    def test_only_one_exact_public_string_argument_can_be_a_diagnostic(self):
        from depositarai.operations import cli

        class HostileText(str):
            def __eq__(self, other):
                raise AssertionError(
                    "must not compare untrusted string subclasses"
                )

            def __hash__(self):
                raise AssertionError(
                    "must not hash untrusted string subclasses"
                )

        private = "private-error-detail-fixture"
        for error_type, code, command in self.owners():
            for arguments in (
                (),
                (private,),
                (HostileText(code),),
                (code, private),
            ):
                with self.subTest(
                    owner=error_type.__module__, arity=len(arguments)
                ):
                    self.assertIsNone(
                        cli._operator_error_code(
                            error_type(*arguments), command or "notice"
                        )
                    )

    def test_unknown_or_nonexact_module_metadata_is_never_an_import_target(
        self,
    ):
        import builtins
        import importlib
        from unittest.mock import patch

        from depositarai.operations import cli

        class HostileOwner(str):
            def __eq__(self, other):
                raise AssertionError(
                    "must not compare untrusted module metadata"
                )

            def __hash__(self):
                raise AssertionError("must not hash untrusted module metadata")

        for owner in (
            "untrusted.fixture.side_effect",
            "depositarai.operations.metadata_sync.errors.extra",
            None,
            17,
            ["depositarai.operations.metadata_sync.errors"],
            HostileOwner("depositarai.operations.metadata_sync.errors"),
        ):
            foreign = type(
                "ProductLifecycleError", (ValueError,), {"__module__": owner}
            )
            error = foreign("product_candidate_invalid")
            with (
                self.subTest(metadata_type=type(owner).__name__),
                patch.object(
                    builtins,
                    "__import__",
                    side_effect=AssertionError("import tripwire"),
                ) as direct,
                patch.object(
                    importlib,
                    "import_module",
                    side_effect=AssertionError("import tripwire"),
                ) as dynamic,
            ):
                diagnostic = cli._operator_error_code(error, "notice")
            self.assertIsNone(diagnostic)
            direct.assert_not_called()
            dynamic.assert_not_called()


class ExtractorDiagnosticCLITests(unittest.TestCase):
    CODES = frozenset(
        {
            "document_extractor_build_failed",
            "document_extractor_cleanup_failed",
            "document_extractor_command_failed",
            "document_extractor_command_timeout",
            "document_extractor_image_invalid",
            "document_extractor_input_changed",
            "document_extractor_input_invalid",
            "document_extractor_inspect_failed",
            "document_extractor_operator_must_be_nonroot",
            "document_extractor_output_limit",
            "document_extractor_report_invalid",
            "document_extractor_settings_invalid",
            "document_extractor_source_invalid",
        }
    )

    def invoke_failure(self, error, command):
        from unittest.mock import patch

        from depositarai.operations import cli
        from depositarai.operations.documents import batches

        arguments = [
            "profile-resources",
            "run",
            "--bundle",
            "/private/never-read-bundle",
            "--state-root",
            "/private/never-read-state",
            "--expected-plan-sha256",
            "a" * 64,
        ]
        owner, action = batches, "run"
        if command == "stage-catalog":
            arguments = [
                "stage-catalog",
                "--state-root",
                "/private/never-read-state",
            ]
            owner, action = cli, "_sync_report"
        output, errors = io.StringIO(), io.StringIO()
        with (
            patch.object(owner, action, side_effect=error),
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            status = cli.main(arguments)
        return status, output.getvalue(), errors.getvalue()

    def assert_failure(self, error, code=None, command="profile-resources"):
        status, output, errors = self.invoke_failure(error, command)
        expected = {
            "schema_version": 1,
            "status": "failed",
            "code": "product_operation_failed",
            "error_type": type(error).__name__,
            "active_changed": False,
        }
        if code is not None:
            expected["error_code"] = code
        self.assertEqual(1, status)
        self.assertEqual("", output)
        self.assertEqual(expected, json.loads(errors))
        for private in ("/private/", "example.test", "raw-docker-output"):
            self.assertNotIn(private, errors)

    def test_registered_codes_are_exact_reviewed_literals(self):
        from depositarai.operations.documents import extractor

        self.assertEqual(self.CODES, extractor.ERROR_CODES)

    def test_fixed_codes_reach_actual_cli_failure_json_and_exit(self):
        from depositarai.operations.documents import extractor

        for code in sorted(self.CODES):
            with self.subTest(code=code):
                self.assert_failure(extractor.ExtractorError(code), code)

    def test_unknown_text_arguments_and_noncanonical_types_stay_private(self):
        from depositarai.operations.documents import extractor

        class DerivedExtractorError(extractor.ExtractorError):
            pass

        class HostileText(str):
            def __eq__(self, other):
                raise AssertionError("must not compare nonexact strings")

            def __hash__(self):
                raise AssertionError("must not hash nonexact strings")

            def __str__(self):
                raise AssertionError("must not stringify exception arguments")

        code = "document_extractor_command_timeout"
        forged = type(
            "ExtractorError", (ValueError,), {"__module__": extractor.__name__}
        )
        foreign = type(
            "ExtractorError",
            (extractor.ExtractorError,),
            {"__module__": "untrusted.fixture"},
        )
        for error in (
            extractor.ExtractorError("document_extractor_unknown"),
            extractor.ExtractorError("/private/resource token=secret"),
            extractor.ExtractorError("https://example.test/private"),
            extractor.ExtractorError("raw-docker-output token=secret"),
            extractor.ExtractorError(),
            extractor.ExtractorError(code, "/private/extra-argument"),
            extractor.ExtractorError(None),
            extractor.ExtractorError(HostileText(code)),
            DerivedExtractorError(code),
            forged(code),
            foreign(code),
        ):
            with self.subTest(error_type=type(error).__name__):
                self.assert_failure(error)

    def test_wrong_command_keeps_fixed_extractor_codes_generic(self):
        from depositarai.operations.documents import extractor

        for code in sorted(self.CODES):
            with self.subTest(code=code):
                self.assert_failure(
                    extractor.ExtractorError(code), command="stage-catalog"
                )

    def test_synthetic_nul_report_preserves_its_fixed_cli_diagnostic(self):
        from depositarai.operations.documents import extractor
        from tests.operations.documents.test_extractor import report

        value = report()
        value["text"] = "station\x00value"
        with self.assertRaises(extractor.ExtractorError) as caught:
            extractor.validate_report(value)
        self.assertEqual(
            "document_extractor_report_invalid", str(caught.exception)
        )
        self.assert_failure(
            caught.exception, "document_extractor_report_invalid"
        )
