"""Check the alarm guides against simulated search logs."""

import json
import os
import subprocess
import sys
import unittest

from depositarai.operations.shared.paths import repository_root
from tests.support.handbook import commands_under

ROOT = repository_root()
FIXTURES = ROOT / "tests/operations/fixtures"
SLOW_SEARCH_PROGRAMS = FIXTURES / "slow_search_programs.sh"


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
        turn = {"event": "turn", "source": "api", "timing_ms": {"queue": 1}}
        partial = json.dumps({"events": [turn]})
        reader = f"python3() {{ echo '{partial}'; return 1; }}\n"
        result = subprocess.run(
            ["bash", "-c", reader + script],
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
        assert json.loads(result.stdout)["timing_ms"] == turn["timing_ms"]


class CLIStartupTests(unittest.TestCase):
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
