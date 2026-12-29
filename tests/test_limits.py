"""Each limit that visitors read about has one source: ``limits.json``."""

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest

from depositarai.api.conversation.message import CROWDED_CHECK_SECONDS
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.retrieval.schemas import RetrievalRequest
from depositarai.api.shared.admission import (
    CHARGED_HEADER,
    PLAIN_WAIT_SECONDS,
    SEARCH_CAPACITY,
    SEARCH_PRIVATE_RESERVE,
    SEARCH_WAIT_SECONDS,
    SEARCH_WAITING,
)
from depositarai.catalog.policy import MAX_DOCUMENTS
from depositarai.catalog.query import (
    AREA_RESERVE,
    DEFAULT_TOP_K,
    MAX_QUERY_TERMS,
    MAX_TOP_K,
)
from depositarai.eligibility import MAX_DATASETS
from depositarai.http_server.body import TURN_HEADER
from depositarai.limits import LIMITS
from depositarai.operations.deployment.public_entry.policy import (
    QUOTA_DEFAULTS,
)
from depositarai.operations.deployment.public_entry.quota import TURN_CEILINGS
from depositarai.operations.deployment.refresh.status import RUN_LIMIT
from depositarai.operations.image_recipes import ANUBIS_IMAGE
from depositarai.reranker.contract import validate_request
from depositarai.scope_classifier import (
    OllamaAdapterError,
    OllamaScopeClassifier,
)
from depositarai.trace.limits import TraceLimits
from depositarai.website_backend.identity import QUOTA_NONCE, QUOTA_REFUND
from depositarai.website_backend.public_reply import (
    SUMMARY_HEADER,
    TURN_STATUS_HEADER,
)
from depositarai.website_backend.user_turn import UserTurn
from tests.support.asgi_client import ASGITestClient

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


@pytest.mark.parametrize(
    ("owner", "method", "error", "missing"),
    [
        (threading.Thread, "start", PermissionError, "threads"),
        (threading.Thread, "start", RuntimeError, "threads"),
        (socket, "socketpair", PermissionError, "socket pair"),
    ],
)
def test_client_reports_what_the_shell_denies(
    monkeypatch, owner, method, error, missing
):
    def denied(*args, **kwargs):
        raise error

    monkeypatch.setattr(owner, method, denied)
    with pytest.raises(RuntimeError, match=missing) as failure:
        ASGITestClient(None)
    assert isinstance(failure.value.__cause__, error)


def test_client_reports_a_denied_wakeup_and_releases_the_pair(monkeypatch):
    worker = Mock()
    monkeypatch.setattr(threading, "Thread", lambda: worker)
    reader, writer = MagicMock(), MagicMock()
    monkeypatch.setattr(socket, "socketpair", lambda: (reader, writer))
    denied = BlockingIOError()
    writer.send.side_effect = denied
    with pytest.raises(RuntimeError, match="socket pair") as failure:
        ASGITestClient(None)
    assert failure.value.__cause__ is denied
    worker.join.assert_called_once()
    writer.send.assert_called_once_with(b"\0")
    for endpoint in (reader, writer):
        endpoint.__exit__.assert_called_once()


def test_changed_package_keeps_the_offline_guard(tmp_path):
    result = _run_changed_package(
        tmp_path,
        ["-c", "import sys; sys.audit('socket.getaddrinfo', 'site.invalid')"],
    )
    assert "A test tried to reach site.invalid." in result.stderr
    assert result.returncode != 0


def test_trace_expiry_uses_the_published_number_of_days():
    assert (
        TraceLimits().ttl_seconds == LIMITS["sharedRecordDays"] * 24 * 60 * 60
    )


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
            "questionCharacters",
            "src/depositarai/reranker/contract.py",
            r"len\(query\) <= (\d+):",
            1,
        ),
        (
            "questionCharacters",
            "src/depositarai/reranker/contract.py",
            r"\(query, (\d+)\),",
            1,
        ),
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
        (
            "questionCharacters",
            "deploy/k3s/my-site/site.yaml",
            r"on the home page, each up to (\d+) characters",
            1,
        ),
        (
            "logFiles",
            "scripts/operations/check-pod-limits.sh",
            r"\$count == (\d+) ",
            1,
        ),
        ("logFileHours", EXPIRY, r"-mmin \+(\d+) ", 60),
        (
            "dashboardNoteDays",
            "deploy/charts/observability/README.md",
            r"notes in the charts for up to (\d+) days",
            1,
        ),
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
    expected = LIMITS[limit] * factor
    assert found == [str(expected)], (
        f"{path}: {limit} expected {expected}, found {found}"
    )


def test_turn_headers_reach_their_readers():
    turn = (ROOT / "web/src/api/turn.ts").read_text()
    http = (ROOT / "web/src/api/http.ts").read_text()
    for header in (SUMMARY_HEADER, TURN_STATUS_HEADER):
        assert f'headers.get("{header}")' in turn
    assert f'headers.get("{CHARGED_HEADER}")' in http
    assert turn.count(f'"{TURN_HEADER}":') == 2

    edge = ROOT / ENTRY / "antibot"
    assert f'"{TURN_HEADER.lower()}"' in (edge / "request.js").read_text()
    nginx = (edge / "nginx.conf.template").read_text()
    variable = TURN_HEADER.lower().replace("-", "_")
    assert f"proxy_set_header {TURN_HEADER} $http_{variable};" in nginx

    lua = ROOT / "src/depositarai/operations/deployment/public_entry"
    refund = (lua / "quota_refund.lua").read_text()
    assert f'local PROOF = "{QUOTA_REFUND}"' in refund
    assert f'local NONCE = "{QUOTA_NONCE.decode().title()}"' in refund


def test_the_generated_limits_match_the_server():
    path = ROOT / "web/src/generated/limits.ts"
    generated = path.read_text().split("export default ", 1)[1]
    values = json.loads(generated.strip().removesuffix(";"))
    for name, expected in LIMITS.items():
        assert values[name] == expected, f"{path}: {name} expected {expected}"


def test_the_proxy_keeps_the_same_log_limits_as_k3s():
    path = ROOT / "deploy/edge-tls/vm.compose.json"
    services = json.loads(path.read_text())["services"]
    assert services
    for service in services.values():
        assert service["logging"] == {
            "driver": "local",
            "options": {
                "max-size": f"{LIMITS['logFileMebibytes']}m",
                "max-file": str(LIMITS["logFiles"]),
            },
        }


def test_both_small_models_take_the_longest_question():
    longest = "水" * LIMITS["questionCharacters"]
    # The image of the reranker doesn't have limits.json.
    validate_request({"query": longest, "passages": ["水"]})
    with pytest.raises(ValueError):
        validate_request({"query": longest + "水", "passages": ["水"]})
    # The scope model counts bytes, and refuses a text that is too long
    # before it asks the server.
    offline = Mock(send=Mock(side_effect=OSError))
    with pytest.raises(OllamaAdapterError, match="upstream_unavailable"):
        OllamaScopeClassifier(transport=offline).assess(longest)


def abuse_rules():
    """Return how many hits in how many minutes make each rule act."""
    script = (ROOT / f"{ANTIBOT}.js").read_text()
    rules = script.split("const rules = {\n")[1].split("};")[0]
    found = re.findall(r"^  (\w+): \[(\d+), (\d+)\],$", rules, re.M)
    assert len(found) == len(rules.splitlines())
    return {name: (int(hits), int(ms) / 60_000) for name, hits, ms in found}


def test_no_counter_of_abuse_lasts_longer_than_the_limit():
    longest = max(minutes for _, minutes in abuse_rules().values())
    assert longest == LIMITS["abuseCountMinutes"]


@pytest.mark.parametrize("page", ["alarms.md", "alarms.zh-TW.md"])
def test_the_alarm_explains_each_rule_that_blocks(page):
    text = (ROOT / "docs/guide/operations" / page).read_text()
    rules = abuse_rules()
    # A repeated question is only logged, and blocks nobody.
    del rules["repeated_query"]
    for rule, expected in rules.items():
        [row] = re.findall(rf"^\| `{rule}` \| (.+) \|$", text, re.M)
        numbers = tuple(map(int, re.findall(r"\d+", row)))
        # English gives the number of hits first, Chinese the time first.
        ordered = expected[::-1] if page.endswith(".zh-TW.md") else expected
        assert numbers == ordered, f"{page}: {rule} expected {ordered}"


def test_the_table_for_operators_has_the_same_numbers():
    path = "docs/guide/reference/limits.md"
    page = (ROOT / path).read_text()
    start = page.index("\n## Fixed limits\n")
    end = page.index("\n## ", start + 1)
    row = re.compile(r"^\|[^|]+\| (\d+) ?(.*) \| `(\w+)` \|$", re.M)
    matches = list(row.finditer(page, start, end))
    rows = [match.groups() for match in matches]
    for match in matches:
        value, _, name = match.groups()
        line = page.count("\n", 0, match.start()) + 1
        assert int(value) == LIMITS[name], (
            f"{path}:{line}: {name} expected {LIMITS[name]}, found {value}"
        )
    assert sorted(name for _, _, name in rows) == sorted(LIMITS)
    units = {"": "", "character": "Characters", "MiB": "Mebibytes"}
    units |= {
        unit: f"{unit.title()}s"
        for unit in ("second", "minute", "hour", "day")
    }
    for _, unit, name in rows:
        assert name.endswith(units[unit.removesuffix("s")])


def test_the_messages_name_the_default_quotas():
    page = (ROOT / "docs/guide/operations/messages.md").read_text()
    rows = re.findall(r"^\| .+ \| (\d+) \| `(quota_\w+)` \|$", page, re.M)
    assert {name: int(number) for number, name in rows} == {
        name: QUOTA_DEFAULTS[name] for name in TURN_CEILINGS
    }


def test_the_public_limits_table_matches_the_entry_defaults():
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


SEARCH_MINUTES = LIMITS["searchMinutes"]
EXTENSIONS = LIMITS["searchExtensions"]
RECORD_DAYS = LIMITS["sharedRecordDays"]
BLOCK_MINUTES = LIMITS["abuseBlockMinutes"]
UNSAFE_HITS, UNSAFE_MINUTES = abuse_rules()["unsafe_refusal"]
LONGEST_HOURS = SEARCH_MINUTES * (1 + EXTENSIONS) / 60
RUN_HOURS = RUN_LIMIT.total_seconds() / 3600
PUBLIC_WAITING = SEARCH_WAITING - SEARCH_PRIVATE_RESERVE
[KEPT] = re.findall(
    r'SEARCH_API_RERANK_CANDIDATES: "(\d+)"',
    (ROOT / "deploy/k3s/chart/workloads.yaml").read_text(),
)
# As recall_limit in api/retrieval/engine.py
SCORED = 2 * int(KEPT)
SMALL_LIST, LARGE_LIST = map(
    int,
    re.findall(
        r"const (?:DEFAULT|EXPANDED)_RESULT_LIMIT = (\d+);",
        (ROOT / "web/src/search/result-limits.ts").read_text(),
    ),
)
VISITOR_DATA = "operations/visitor-data.md"
OPEN = "operations/open-to-visitors.md"
PROXY = "operations/machine-in-front.md"
LOG_FILES = LIMITS["logFiles"]
LOG_SIZE = LIMITS["logFileMebibytes"]
# The daily timer can take another day to reach an expired file.
LOG_DAYS = LIMITS["logFileHours"] / 24 + 1
MESSAGES = "operations/messages.md"
REFERENCE = "reference/limits.md"


@pytest.mark.parametrize(
    ("page", "pattern", "expected"),
    [
        ("using-search.md", r"search lasts (\d+) minutes", SEARCH_MINUTES),
        ("using-search.md", r"Keep for (\d+) more minutes", SEARCH_MINUTES),
        ("using-search.md", r"use it up to (\w+) times", EXTENSIONS),
        (
            "using-search.md",
            r"up to (\d+) questions",
            LIMITS["searchQuestions"],
        ),
        ("using-search.md", r"this record after (\w+) days", RECORD_DAYS),
        ("using-search.zh-TW.md", r"搜尋會保留 (\d+) 分鐘", SEARCH_MINUTES),
        ("using-search.zh-TW.md", r"再保留 (\d+) 分鐘", SEARCH_MINUTES),
        ("using-search.zh-TW.md", r"延長(\w+)次", EXTENSIONS),
        ("using-search.zh-TW.md", r"提問 (\d+) 次", LIMITS["searchQuestions"]),
        ("using-search.zh-TW.md", r"紀錄會在(\w)天後刪除", RECORD_DAYS),
        (VISITOR_DATA, r"The (\w+) days of a shared search", RECORD_DAYS),
        (
            "deploy/k3s/chart/values.yaml",
            r"A shared link opens a copy for (\w+) days",
            RECORD_DAYS,
        ),
        (
            VISITOR_DATA,
            r"replaces every (\d+) hours",
            LIMITS["sourceKeyHours"],
        ),
        (VISITOR_DATA, r"(\w+) files of \d+ MiB", LOG_FILES),
        (VISITOR_DATA, r"\w+ files of (\d+) MiB", LOG_SIZE),
        (VISITOR_DATA, r"its (\w+) files are", LOG_FILES),
        (VISITOR_DATA, r"older than (\d+) hours", LOG_DAYS * 24),
        (VISITOR_DATA, r"-mmin \+(\d+)", LOG_DAYS * 24 * 60),
        (VISITOR_DATA, r"deleted within (\w+) days", LOG_DAYS),
        ("using-search.md", r"deleted within (\w+) days", LOG_DAYS),
        ("using-search.zh-TW.md", r"寫滿的檔案會在(\w)天內刪除", LOG_DAYS),
        (OPEN, r"more than (\w+) files can hold", LOG_FILES),
        (OPEN, r"container-log-max-size=(\d+)Mi", LOG_SIZE),
        (OPEN, r"container-log-max-files=(\d+)", LOG_FILES),
        (OPEN, r"limits are \x60(\d+)Mi\x60", LOG_SIZE),
        (OPEN, r"limits are \x60\d+Mi\x60 and \x60(\d+)\x60", LOG_FILES),
        (OPEN, r"gone after (\w+) days", LOG_DAYS),
        *(
            (PROXY, rf'\.{field}\["max-size"\] == "(\d+)m"', LOG_SIZE)
            for field in ("options", "Config")
        ),
        *(
            (PROXY, rf'\.{field}\["max-file"\] == "(\d+)"', LOG_FILES)
            for field in ("options", "Config")
        ),
        (VISITOR_DATA, r"\| A folder of its own \| (\d+) days", RECORD_DAYS),
        (VISITOR_DATA, r"keep one conversation for (\w+) days", RECORD_DAYS),
        (
            "operations/withdraw-a-dataset.md",
            r"has their titles, for (\w+) days",
            RECORD_DAYS,
        ),
        (VISITOR_DATA, r"(\d+) minutes plus up to", SEARCH_MINUTES),
        (VISITOR_DATA, r"up to (\w+) extensions", EXTENSIONS),
        (VISITOR_DATA, r"extensions of (\d+) minutes", SEARCH_MINUTES),
        (VISITOR_DATA, r"lasts at most (\w+) hours", LONGEST_HOURS),
        (VISITOR_DATA, r"(\w+) hours before the question", LONGEST_HOURS),
        (VISITOR_DATA, r"(\w+) hours after it", LONGEST_HOURS),
        (VISITOR_DATA, r"Allow up to (\w+) hours", LONGEST_HOURS),
        (VISITOR_DATA, r"together for up to (\w+) hours", LONGEST_HOURS),
        (REFERENCE, r"lasts at most (\w+) hours", LONGEST_HOURS),
        (
            REFERENCE,
            r"last (\w+) minutes",
            LIMITS["searchWarningSeconds"] / 60,
        ),
        (
            "operations/withdraw-a-dataset.md",
            r"Up to (\w+) hours for a search",
            LONGEST_HOURS,
        ),
        *(
            (page, r"answers (\w+) question at a time", SEARCH_CAPACITY)
            for page in ("architecture.md", "is-it-for-you.md")
        ),
        *(
            (page, r"(\w+) more can wait", PUBLIC_WAITING)
            for page in ("architecture.md", "is-it-for-you.md")
        ),
        (MESSAGES, r"(\w+) such refusals in", UNSAFE_HITS),
        (MESSAGES, r"such refusals in (\w+) minutes", UNSAFE_MINUTES),
        (MESSAGES, r"(?:for|of) (\w+) minutes", BLOCK_MINUTES),
        ("operations/alarms.md", r"visitor for (\d+) minutes", BLOCK_MINUTES),
        ("operations/alarms.zh-TW.md", r"訪客封鎖 (\d+) 分鐘", BLOCK_MINUTES),
        (
            "operations.md",
            r"blocked this visitor for (\d+) minutes",
            BLOCK_MINUTES,
        ),
        ("operations.zh-TW.md", r"訪客封鎖 (\d+) 分鐘", BLOCK_MINUTES),
        (
            "operations/alarms.md",
            r"unsafe_refusal\x60 in the last (\w+) minutes",
            BLOCK_MINUTES,
        ),
        (
            "operations/alarms.zh-TW.md",
            r"最近(\w+)分鐘內是否有 \x60rule=unsafe_refusal",
            BLOCK_MINUTES,
        ),
        (REFERENCE, r"so (\w+) visitors can wait", PUBLIC_WAITING),
        *(
            (page, r"一次只處理(\w)個問題", SEARCH_CAPACITY)
            for page in ("architecture.zh-TW.md", "is-it-for-you.zh-TW.md")
        ),
        *(
            (page, r"另外最多(\w)個排隊", PUBLIC_WAITING)
            for page in ("architecture.zh-TW.md", "is-it-for-you.zh-TW.md")
        ),
        ("reference/results.md", r"returns its (\d+) best", MAX_TOP_K),
        ("reference/results.md", r"adds up to (\w+) more", AREA_RESERVE),
        ("reference/results.md", r"text of up to (\d+) datasets", SCORED),
        ("reference/results.md", r"The best (\d+) stay", KEPT),
        ("architecture.md", r"each of up to (\d+) datasets", SCORED),
        ("architecture.md", r"has up to (\w+) datasets", SMALL_LIST),
        (
            "architecture.md",
            r"up to (\w+) after \*\*Show\s+more\s+results",
            LARGE_LIST,
        ),
        ("architecture.zh-TW.md", r"最多處理 (\d+) 個", SCORED),
        ("architecture.zh-TW.md", r"一開始最多有(\w+)個資料集", SMALL_LIST),
        ("architecture.zh-TW.md", r"後最多有(\w+)個", LARGE_LIST),
        ("architecture.md", r"you wait (\d+) seconds", SEARCH_WAIT_SECONDS),
        ("architecture.zh-TW.md", r"等了 (\d+) 秒", SEARCH_WAIT_SECONDS),
        (REFERENCE, r"line has (\w+) places", SEARCH_WAITING),
        (REFERENCE, r"(\w+) is kept for", SEARCH_PRIVATE_RESERVE),
        (
            REFERENCE,
            r"can wait, for up to (\d+) seconds",
            SEARCH_WAIT_SECONDS,
        ),
        (
            REFERENCE,
            r"subject model gets (\w+) seconds",
            CROWDED_CHECK_SECONDS,
        ),
        (
            "reference/questions.md",
            r"It has (\w+) seconds",
            CROWDED_CHECK_SECONDS,
        ),
        (REFERENCE, r"up to\s+(\d+) words", MAX_QUERY_TERMS),
        (REFERENCE, r"first (\d+) words of a topic", MAX_QUERY_TERMS),
        (
            "reference/api.md",
            r"first (\d+) words of the subject",
            MAX_QUERY_TERMS,
        ),
        ("operations/nightly-refresh.md", r"last (\d+) hours", RUN_HOURS),
        ("operations/alarms.md", r"ended for (\d+) hours", RUN_HOURS),
        ("operations/alarms.md", r"ended over (\d+) hours", RUN_HOURS),
        (
            "operations/alarms.zh-TW.md",
            r"已有 (\d+) 小時沒有任何每晚更新",
            RUN_HOURS,
        ),
        (
            "operations/alarms.zh-TW.md",
            r"上次更新已超過 (\d+) 小時",
            RUN_HOURS,
        ),
        (REFERENCE, r"waits up to (\w+) seconds", PLAIN_WAIT_SECONDS),
        (
            "is-it-for-you.md",
            r"([\d,]+) datasets after filtering",
            MAX_DOCUMENTS,
        ),
        (
            "is-it-for-you.zh-TW.md",
            r"篩選後最多有 ([\d,]+) 個資料集",
            MAX_DOCUMENTS,
        ),
        (
            "operations/install.md",
            r"at most ([\d,]+) public datasets",
            MAX_DOCUMENTS,
        ),
        (
            "operations/another-ckan-site.md",
            r"takes at most ([\d,]+) datasets",
            MAX_DOCUMENTS,
        ),
        (
            "operations/withdraw-a-dataset.md",
            r"already holds ([\d,]+) datasets",
            MAX_DATASETS,
        ),
        ("reference/api.md", r"cards you want, from 1 to (\d+)", MAX_TOP_K),
        ("reference/api.md", r"Without it, you get (\d+)", DEFAULT_TOP_K),
        (
            "reference/api.md",
            r"question, up to (\d+) characters",
            LIMITS["questionCharacters"],
        ),
        (
            REFERENCE,
            r"reranker takes (\d+) characters",
            LIMITS["questionCharacters"],
        ),
        (
            "reference/questions.md",
            r"longer than (\d+) characters",
            LIMITS["questionCharacters"],
        ),
        (
            "operations/your-own-agents.md",
            r"A message \| (\d+) characters",
            LIMITS["questionCharacters"],
        ),
        (
            "operations/your-own-agents.zh-TW.md",
            r"訊息 \| (\d+) 個字元",
            LIMITS["questionCharacters"],
        ),
    ],
)
def test_prose_repeats_the_limit(page, pattern, expected):
    path = page if page.startswith("deploy/") else f"docs/guide/{page}"
    text = (ROOT / path).read_text()
    matches = list(re.finditer(pattern, text))
    assert matches, f"{path}: missing {pattern}"
    for match in matches:
        line = text.count("\n", 0, match.start(1)) + 1
        value = match[1]
        words = {
            "one": 1,
            "two": 2,
            "three": 3,
            "four": 4,
            "five": 5,
            "seven": 7,
            "ten": 10,
            "twenty": 20,
            "一": 1,
            "三": 3,
            "五": 5,
            "七": 7,
            "十": 10,
            "二十": 20,
            "兩": 2,
        }
        number = words.get(value.lower(), value.replace(",", ""))
        assert str(number) == str(expected).removesuffix(".0"), (
            f"{path}:{line}: expected {expected}, found {value}"
        )


@pytest.mark.parametrize(
    "model", [UserTurn, TurnRequest, ConditionEditRequest, RetrievalRequest]
)
def test_card_defaults_agree(model):
    assert model.model_fields["top_k"].default == DEFAULT_TOP_K


def test_the_page_can_request_both_list_sizes():
    assert 0 < SMALL_LIST < LARGE_LIST <= MAX_TOP_K


def test_the_code_limits_point_to_their_definitions():
    path = "docs/guide/reference/limits.md"
    page = (ROOT / path).read_text()
    rows = re.finditer(
        r"^\| (`[A-Z_]+`.*?) \| .*? \| `([^`]+)` \|$", page, re.M
    )
    for row in rows:
        names, file = row.groups()
        source = (ROOT / "src/depositarai" / file).read_text()
        line = page.count("\n", 0, row.start()) + 1
        for name in re.findall(r"`([A-Z_]+)`", names):
            assert re.search(rf"^{name} = ", source, re.M), (
                f"{path}:{line}: {name} is not defined in {file}"
            )


def test_the_browser_check_is_the_version_that_was_read():
    assert (LIMITS["checkMinutes"], LIMITS["referrerMinutes"]) == (30, 1)
    assert "/anubis:v1.29.0@" in ANUBIS_IMAGE, (
        "Anubis has checkMinutes and referrerMinutes built in. Read both in "
        "lib/anubis.go and lib/http.go of the new version, then change this."
    )
