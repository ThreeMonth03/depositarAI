"""Each limit that visitors read about has one source: ``limits.json``."""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from depositarai.catalog.query import MAX_TOP_K
from depositarai.limits import LIMITS
from depositarai.operations.image_recipes import ANUBIS_IMAGE
from depositarai.reranker.contract import validate_request
from depositarai.scope_classifier import (
    OllamaAdapterError,
    OllamaScopeClassifier,
)

ROOT = Path(__file__).parents[1]
CHANGED = {
    "searchMinutes": 41,
    "searchExtensions": 3,
    "searchWarningSeconds": 90,
    "searchQuestions": 23,
    "questionCharacters": 800,
    "replyMinutes": 12,
    "passHours": 25,
    "sharingHours": 26,
    "sharedRecords": 90,
    "sharedRecordDays": 6,
    "sourceKeyHours": 23,
}
ENTRY = "deploy/config/public-entry"
ANTIBOT = f"{ENTRY}/antibot/abuse-control"
MONITORING = "deploy/charts/observability/templates/workloads.yaml"
EXPIRY = "deploy/systemd/depositarai-k3s-expiry.service"


def test_changed_package_keeps_the_offline_guard(tmp_path):
    result = _run_changed_package(
        tmp_path,
        ["-c", "import sys; sys.audit('socket.getaddrinfo', 'site.invalid')"],
    )
    assert "A test tried to reach site.invalid." in result.stderr
    assert result.returncode != 0


def test_the_server_uses_a_changed_file(tmp_path):
    started = _run_changed_package(
        tmp_path, ["-m", "tests.support.limits_report"]
    )
    assert started.returncode == 0, started.stderr
    # The lines before are the events that the website logs.
    assert json.loads(started.stdout.splitlines()[-1]) == CHANGED


def _run_changed_package(tmp_path: Path, arguments: list[str]):
    package = shutil.copytree(
        ROOT / "src/depositarai",
        tmp_path / "depositarai",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    (package / "limits.json").write_text(json.dumps({**LIMITS, **CHANGED}))
    return subprocess.run(
        [sys.executable, *arguments],
        cwd=ROOT,
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join(
                (str(tmp_path), os.environ["PYTHONPATH"])
            ),
        },
        capture_output=True,
        text=True,
        timeout=60,
    )


# These files can't read the limits, so they repeat them. Each row finds one
# place, because two in one row would hide that one of them is gone. The last
# number says how many units of the file are one unit of the limit.
@pytest.mark.parametrize(
    ("limit", "path", "pattern", "factor"),
    [
        (
            "passHours",
            "deploy/k3s/chart/workloads.yaml",
            r"COOKIE_EXPIRATION_TIME: (\d+)h",
            1,
        ),
        (
            "sourceKeyHours",
            f"{ENTRY}/abuse.lua",
            r'"hmac", fresh, (\d+)',
            3600,
        ),
        (
            "sourceKeyHours",
            "deploy/edge-tls/abuse.conf",
            r"zone=audit_keys:\S+ timeout=(\d+)h",
            1,
        ),
        (
            "abuseSampleMinutes",
            f"{ANTIBOT}.conf.template",
            r"zone=abuse_samples:.* timeout=(\d+)m",
            1,
        ),
        (
            "abuseSampleMinutes",
            f"{ANTIBOT}.conf.template",
            r"zone=abuse_log_budget:.* timeout=(\d+)m",
            1,
        ),
        (
            "abuseSampleMinutes",
            f"{ANTIBOT}.js",
            r"counts\.incr\(key, 1, 0, (\d+)\)",
            60_000,
        ),
        (
            "abuseCountMinutes",
            f"{ANTIBOT}.conf.template",
            r"zone=abuse_counts:.* timeout=(\d+)m",
            1,
        ),
        (
            "abuseBlockMinutes",
            f"{ANTIBOT}.conf.template",
            r"zone=abuse_blocks:.* timeout=(\d+)m",
            1,
        ),
        (
            "abuseBlockMinutes",
            f"{ANTIBOT}.conf.template",
            r"\$abuse_block_ttl {[^}]* default (\d+);",
            60,
        ),
        (
            "abuseBlockMinutes",
            f"{ANTIBOT}.js",
            r"BLOCK_MS = (\d+) \* 60 \* 1000;",
            1,
        ),
        (
            "logFiles",
            "deploy/k3s/host/k3s-config.yaml",
            r"container-log-max-files=(\d+)\n",
            1,
        ),
        (
            "logFileMebibytes",
            "deploy/k3s/host/k3s-config.yaml",
            r"container-log-max-size=(\d+)Mi\n",
            1,
        ),
        ("logFileHours", EXPIRY, r"-mmin \+(\d+) ", 60),
        *(
            (
                "dashboardNoteDays",
                MONITORING,
                rf'GF_{notes}_MAX_AGE, value: {{{{ printf "%dd" \(min (\d+) ',
                1,
            )
            for notes in (
                "ANNOTATIONS_DASHBOARD",
                "ANNOTATIONS_API",
                "UNIFIED_ALERTING_STATE_HISTORY_ANNOTATIONS",
            )
        ),
        (
            "alarmRecordDays",
            MONITORING,
            r'NOTIFICATION_LOG_RETENTION, value: "(\d+)d"',
            1,
        ),
    ],
)
def test_other_files_repeat_the_limit(limit, path, pattern, factor):
    found = re.findall(pattern, (ROOT / path).read_text())
    assert found == [str(LIMITS[limit] * factor)], f"{path}: {limit}"


def test_both_small_models_take_the_longest_question():
    longest = "水" * LIMITS["questionCharacters"]
    # The image of the reranker doesn't have limits.json.
    validate_request({"query": longest, "passages": ["水"]})
    # The scope model counts bytes, and refuses a text that is too long
    # before it asks the server.
    offline = Mock(send=Mock(side_effect=OSError))
    with pytest.raises(OllamaAdapterError, match="upstream_unavailable"):
        OllamaScopeClassifier(transport=offline).assess(longest)


def test_no_counter_of_abuse_lasts_longer_than_the_limit():
    script = (ROOT / f"{ANTIBOT}.js").read_text()
    rules = script.split("const rules = {\n")[1].split("};")[0]
    windows = re.findall(r"^  \w+: \[\d+, (\d+)\],$", rules, re.M)
    assert len(windows) == len(rules.splitlines())
    longest = max(map(int, windows))
    assert longest == LIMITS["abuseCountMinutes"] * 60_000


def test_the_table_for_operators_has_the_same_numbers():
    page = (ROOT / "docs/guide/reference/limits.md").read_text()
    table = page.split("\n## Fixed limits\n")[1].split("\n## ")[0]
    rows = re.findall(r"^\|[^|]+\| (\d+) ?(.*) \| `(\w+)` \|$", table, re.M)
    assert {name: int(value) for value, _, name in rows} == LIMITS
    units = {"": "", "character": "Characters", "MiB": "Mebibytes"}
    units |= {
        unit: f"{unit.title()}s"
        for unit in ("second", "minute", "hour", "day")
    }
    for _, unit, name in rows:
        assert name.endswith(units[unit.removesuffix("s")])


def test_the_public_limits_table_matches_the_entry_defaults():
    from depositarai.operations.deployment.public_entry.policy import (
        QUOTA_DEFAULTS,
    )

    page = (ROOT / "docs/guide/reference/limits.md").read_text()
    pattern = r"^\|[^|]+\| (\d+) \| `entryPolicy\.(\w+)` \|$"
    rows = re.findall(pattern, page, re.M)
    assert {key: int(number) for number, key in rows} == {
        key: value
        for key, value in QUOTA_DEFAULTS.items()
        if not key.endswith("_seconds")
    }
    assert QUOTA_DEFAULTS["quota_window_seconds"] == 3600
    assert QUOTA_DEFAULTS["session_window_seconds"] == 3600


def test_the_visitor_guide_uses_the_search_limits():
    guide = (ROOT / "docs/guide/using-search.md").read_text()
    match = re.search(
        r"search lasts (\d+) minutes from your first question\.\*\*.{0,300}"
        r"You can ask up to (\d+) questions",
        " ".join(guide.split()),
    )
    assert match
    minutes, questions = match.groups()
    assert int(minutes) == LIMITS["searchMinutes"]
    assert int(questions) == LIMITS["searchQuestions"]


def test_the_page_can_request_both_list_sizes():
    source = (ROOT / "web/src/search/result-limits.ts").read_text()
    sizes = re.findall(
        r"const (?:DEFAULT|EXPANDED)_RESULT_LIMIT = (\d+);", source
    )
    small, large = map(int, sizes)
    assert 0 < small < large <= MAX_TOP_K


def test_the_session_capacity_reference_leads_to_its_definition():
    page = (ROOT / "docs/guide/reference/limits.md").read_text()
    [file] = re.findall(r"^\| `SESSION_CAPACITY` .*?\| `([^`]+)`", page, re.M)
    source = ROOT / "src/depositarai" / file
    assert re.search(r"^SESSION_CAPACITY = ", source.read_text(), re.M)


def test_the_browser_check_is_the_version_that_was_read():
    assert (LIMITS["checkMinutes"], LIMITS["referrerMinutes"]) == (30, 1)
    assert "/anubis:v1.29.0@" in ANUBIS_IMAGE, (
        "Anubis has checkMinutes and referrerMinutes built in. Read both in "
        "lib/anubis.go and lib/http.go of the new version, then change this."
    )
