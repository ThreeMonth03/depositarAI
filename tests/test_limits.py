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

from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.retrieval.schemas import RetrievalRequest
from depositarai.api.shared.admission import (
    PLAIN_WAIT_SECONDS,
    SEARCH_CAPACITY,
    SEARCH_PRIVATE_RESERVE,
    SEARCH_WAIT_SECONDS,
    SEARCH_WAITING,
)
from depositarai.catalog.policy import MAX_DOCUMENTS
from depositarai.catalog.query import DEFAULT_TOP_K, MAX_TOP_K
from depositarai.eligibility import MAX_DATASETS
from depositarai.limits import LIMITS
from depositarai.operations.image_recipes import ANUBIS_IMAGE
from depositarai.reranker.contract import validate_request
from depositarai.scope_classifier import (
    OllamaAdapterError,
    OllamaScopeClassifier,
)
from depositarai.website_backend.user_turn import UserTurn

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
    expected = LIMITS[limit] * factor
    assert found == [str(expected)], (
        f"{path}: {limit} expected {expected}, found {found}"
    )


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
    assert {name for _, _, name in rows} == LIMITS.keys()
    for value, _, name in rows:
        line = page[: page.index(f"`{name}`", page.index(table))].count("\n")
        assert int(value) == LIMITS[name], (
            f"docs/guide/reference/limits.md:{line + 1}: {name} "
            f"expected {LIMITS[name]}, found {value}"
        )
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


SEARCH_MINUTES = LIMITS["searchMinutes"]
EXTENSIONS = LIMITS["searchExtensions"]
LONGEST_HOURS = SEARCH_MINUTES * (1 + EXTENSIONS) / 60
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
        ("using-search.zh-TW.md", r"搜尋會保留 (\d+) 分鐘", SEARCH_MINUTES),
        ("using-search.zh-TW.md", r"再保留 (\d+) 分鐘", SEARCH_MINUTES),
        ("using-search.zh-TW.md", r"延長(\w+)次", EXTENSIONS),
        ("using-search.zh-TW.md", r"提問 (\d+) 次", LIMITS["searchQuestions"]),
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
        (REFERENCE, r"so (\w+) visitors can wait", PUBLIC_WAITING),
        *(
            (page, r"一次只處理(\w)個問題", SEARCH_CAPACITY)
            for page in ("architecture.zh-TW.md", "is-it-for-you.zh-TW.md")
        ),
        *(
            (page, r"另外最多(\w)個排隊", PUBLIC_WAITING)
            for page in ("architecture.zh-TW.md", "is-it-for-you.zh-TW.md")
        ),
        ("reference/results.md", r"The best (\d+) stay", KEPT),
        ("architecture.md", r"each of up to (\d+) datasets", SCORED),
        ("architecture.md", r"has up to (\w+) datasets", SMALL_LIST),
        ("architecture.md", r"up to (\w+) after \*\*Load", LARGE_LIST),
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
def test_guide_repeats_the_limit(page, pattern, expected):
    path = f"docs/guide/{page}"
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
            "ten": 10,
            "twenty": 20,
            "一": 1,
            "三": 3,
            "五": 5,
            "十": 10,
            "二十": 20,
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
