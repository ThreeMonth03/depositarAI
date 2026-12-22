"""Replay the same fake-planner turns through main and the candidate.

Run with python -m tests.support.compare_conversation --help. The long-form
and multi-turn corpora are local inputs so private examples stay outside Git.
"""

import argparse
import io
import json
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
from collections import Counter
from contextlib import contextmanager, redirect_stdout
from copy import deepcopy
from hashlib import sha256
from importlib import import_module
from inspect import signature
from pathlib import Path
from unittest.mock import patch

LEGACY_API_TEST = "test_conversation"
COORDINATED_TOPIC_TESTS = (
    "test_topic_completion_leaves_condition_clauses_out_of_retrieval",
    "test_topic_completion_preserves_applied_time_and_file_conditions",
    "test_topic_completion_leaves_alternatives_to_the_planner",
)


def _expectations():
    """Load reviewed main and candidate outcomes for intentional changes."""
    return json.loads(
        Path(__file__)
        .with_name("conversation_differences.json")
        .read_text(encoding="utf-8")
    )


def _api_test_modules():
    from tests.api.conversation import (
        test_conversation_catalog,
        test_conversation_choices,
        test_conversation_condition_edits,
        test_conversation_file_grounding,
        test_conversation_http_endpoints,
        test_conversation_overview_handoff,
        test_conversation_places,
        test_conversation_planner,
        test_conversation_time_turns,
        test_conversation_topic_turns,
        test_conversation_translation,
        test_conversation_turn_replies,
    )

    return (
        test_conversation_catalog,
        test_conversation_choices,
        test_conversation_condition_edits,
        test_conversation_file_grounding,
        test_conversation_http_endpoints,
        test_conversation_overview_handoff,
        test_conversation_places,
        test_conversation_planner,
        test_conversation_time_turns,
        test_conversation_topic_turns,
        test_conversation_translation,
        test_conversation_turn_replies,
    )


def _record_api(base, names, group):
    modules = _api_test_modules()
    test_classes = tuple(module.ConversationHTTPTests for module in modules)
    rows = []
    counts = Counter()

    class RecordingTest(*test_classes):
        model = None

        def use_model_output(self, **fields):
            self.model = super().use_model_output(**fields)
            return self.model

        def send(self, *, clarification=False, **body):
            name = self._testMethodName.removeprefix("test_")
            counts[name] += 1
            row = {
                "id": f"{group}/{name}/{counts[name]}",
                "request": body,
                "capability": clarification,
                "scope": deepcopy(self.backend.scope),
            }
            if self.model is None:
                row["plan"] = deepcopy(self.backend.plan)
            else:
                row["model"] = json.loads(
                    self.model.return_value["visible_output"]
                )
            rows.append(row)
            response = super().send(clarification=clarification, **body)
            if (
                self.model is not None
                and self.slot_fixture
                and self.model.call_args
            ):
                from tests.support.conversation_http import fixture_roles

                mentions = json.loads(self.model.call_args.args[1]).get(
                    "mentions"
                )
                if mentions:
                    row["roles"] = fixture_roles(mentions, self.slot_fixture)
                    row["preserve_fields"] = self.slot_fixture[2]
            return response

    selected = names or _added_api_methods(base, modules)
    _run_recording(RecordingTest, selected)
    return rows


def _test_diff(base, files):
    return subprocess.check_output(
        [
            "git",
            "diff",
            "-U0",
            "--find-renames",
            base,
            "--",
            *files,
        ],
        text=True,
    )


def _added_api_methods(base, modules):
    files = [Path(module.__file__).name for module in modules]
    paths = [
        f"{directory}/{file}"
        for file in files
        for directory in ("tests/api/conversation", "search/tests")
    ]
    # A pre-split base reports every moved method as an addition.
    old_diff = _test_diff(base, [f"search/tests/{LEGACY_API_TEST}.py"])
    moved = set(re.findall(r"^-(    def test_\w+\(.*)$", old_diff, re.M))
    declarations = re.findall(
        r"^\+(    def (test_\w+)\(.*)$", _test_diff(base, paths), re.M
    )
    return [
        name for declaration, name in declarations if declaration not in moved
    ]


def _added_methods(base, *files):
    return re.findall(
        r"^\+    def (test_\w+)\(", _test_diff(base, files), re.M
    )


def _run_recording(test_class, names):
    suite = unittest.TestSuite(
        test_class(name) for name in names if hasattr(test_class, name)
    )
    report = io.StringIO()
    result = unittest.TextTestRunner(stream=report).run(suite)
    if not result.wasSuccessful():
        raise AssertionError(report.getvalue())


def _record_browser(base):
    from tests.website_backend.test_website import WebHTTPTests

    rows = []
    counts = Counter()
    sessions = {}

    class RecordingTest(WebHTTPTests):
        def use_conversation_engine(self):
            self.backend = super().use_conversation_engine()
            return self.backend

        def reference_turn(self, query, version, status="ok"):
            name = self._testMethodName.removeprefix("test_")
            counts[name] += 1
            session = sessions.setdefault(
                (name, self.token), f"{name}/{counts[name]}"
            )
            item = self.store.get(self.token)
            rows.append(
                {
                    "id": f"synthetic-browser/{name}/{counts[name]}",
                    "session": session,
                    "request": {"query": query},
                    "plan": deepcopy(self.backend.plan),
                    "initial": {
                        "state": item.state.model_dump(),
                        "pending": item.pending,
                    },
                    "choice": item.pending_choice.model_dump()
                    if item.pending_choice
                    else None,
                }
            )
            return super().reference_turn(query, version, status)

    selected = _added_methods(
        base,
        "search/tests/test_search_web.py",
        "tests/website_backend/test_website.py",
    )
    _run_recording(RecordingTest, selected)
    return rows


def _narratives(path):
    for index, line in enumerate(path.read_text().splitlines(), 1):
        query, topic = line.split("\t")
        period = "keep"
        if "近十年" in query:
            period = {
                "kind": "relative",
                "mode": "rolling",
                "unit": "year",
                "value": 10,
                "text": "近十年",
            }
        files = (
            {"include": "keep", "exclude": ["PDF"]}
            if "不要 PDF" in query
            else "keep"
        )
        yield {
            "id": f"narratives/{index}",
            "request": {"query": query},
            "roles": ["exclude"] if files != "keep" else [],
            "model": {
                "action": "new_search",
                "topic": topic,
                "time": period,
                "formats": files,
                "extensions": "keep",
                "reason": "none",
            },
        }


def _multi_turn(path):
    session = 0
    for row in json.loads(path.read_text()):
        if row is None:
            session += 1
        else:
            yield {
                "id": f"historical-dialogues/{row['id']}",
                "session": f"historical/{session}",
                "request": {"query": row["query"]},
                "model": row["model"],
                "roles": row.get("roles", []),
            }


@contextmanager
def _fake_model(backend, row):
    from search.api.conversation.planner_models import ModelTurnPlan, TurnPlan
    from search.api.conversation.worker import plan

    if "model" not in row:
        backend.plan = {
            key: value
            for key, value in row["plan"].items()
            if key in TurnPlan.model_fields
        }
        yield
        return
    model = {
        key: value
        for key, value in row["model"].items()
        if key in ModelTurnPlan.model_fields
    }
    backend_call = backend.call

    async def call(operation, payload, timeout):
        if operation == "conversation_plan":
            return plan(payload)
        return await backend_call(operation, payload, timeout)

    def generate(_prompt, message, _schema, **_kwargs):
        mentions = json.loads(message).get("mentions")
        reply = model
        if mentions and row.get("roles"):
            support = "tests.support.conversation_http"
            if not Path("tests/support/conversation_http.py").is_file():
                support = "search.tests.conversation_test_support"
            reply = import_module(support).with_slot_reply(
                model,
                mentions,
                row["roles"],
                preserve_fields=row.get("preserve_fields", False),
            )
        assert not mentions or "mention_roles" in reply, (row["id"], mentions)
        return {"status": "ok", "visible_output": json.dumps(reply)}

    with (
        patch.object(backend, "call", call),
        patch("search.api.conversation.worker.ModelTransport"),
        patch("search.api.conversation.worker.LocalPlanner") as worker,
    ):
        worker.return_value.generate.side_effect = generate
        yield


def _result(response, value, backend):
    return {
        "http": response.status_code,
        "status": value.get("status"),
        "state": value.get("state"),
        "retrieval": [
            [payload["query"], payload["conditions"]]
            for op, payload, _ in backend.calls
            if op == "retrieve"
        ],
    }


def _replay_api(rows, summarize):
    support = "tests.support.conversation_http"
    try:
        test = import_module(support).ConversationHTTPCase()
    except ModuleNotFoundError as error:
        if error.name != support:
            raise
        # Replay can run from an archived checkout predating the split.
        if Path("search/tests/conversation_test_support.py").is_file():
            old = import_module("search.tests.conversation_test_support")
            test = old.ConversationHTTPCase()
        else:
            legacy = import_module(f"search.tests.{LEGACY_API_TEST}")
            test = legacy.ConversationHTTPTests()

    test.setUp()
    capable = "clarification" in signature(test.send).parameters
    try:
        for row in rows:
            test.backend.calls.clear()
            test.backend.scope = row.get("scope", {"decision": "search"})
            request = row["request"].copy()
            if capable:
                request["clarification"] = row.get("capability", False)
            with _fake_model(test.backend, row):
                response = test.send(**request)
            yield row["id"], summarize(response, response.json(), test.backend)
    finally:
        test.doCleanups()


def _seed_browser(test, row):
    from search.api.conversation.planner_models import TurnPlan
    from search.api.conversation.wire_types import SearchState

    if initial := row.get("initial"):
        item = test.store.get(test.token)
        item.state = SearchState.model_validate(initial["state"])
        item.pending = initial["pending"]
        if row.get("choice") and "clarification" in TurnPlan.model_fields:
            item.pending_choice = _browser_choice(row["choice"])


def _browser_choice(data):
    from search.api.conversation.planner_models import ClarificationOptions

    return ClarificationOptions.model_validate(data)


def _replay_browser(sessions, summarize):
    if Path("tests/website_backend/test_website.py").is_file():
        from tests.website_backend.test_website import WebHTTPTests
    else:
        from search.tests.test_search_web import WebHTTPTests
    from search.web import origin

    for rows in sessions.values():
        test = WebHTTPTests()
        test.setUp()
        backend = test.use_conversation_engine()
        version = 0
        try:
            _seed_browser(test, rows[0])
            for row in rows:
                backend.calls.clear()
                with _fake_model(backend, row):
                    response = test.client.post(
                        getattr(origin, "OPERATOR_PREFIX", "") + "/api/turn",
                        json={**row["request"], "version": version},
                        headers=test.headers,
                    )
                body = response.json()
                version = body.get("version", version)
                result = summarize(response, body.get("result", {}), backend)
                result["committed"] = test.store.get(
                    test.token
                ).state.model_dump()
                yield row["id"], result
        finally:
            test.doCleanups()


def _replay(rows, summarize=_result):
    sessions = {}
    direct = []
    for row in rows:
        if session := row.get("session"):
            sessions.setdefault(session, []).append(row)
        else:
            direct.append(row)
    return dict(
        [
            *_replay_api(direct, summarize),
            *_replay_browser(sessions, summarize),
        ]
    )


def _run_revision(root, rows):
    # Import the revision under test from its own directory.
    source = str(Path(__file__).resolve())
    runner = (
        "import json, runpy, sys; "
        "replay = runpy.run_path(sys.argv[1])['_replay']; "
        "json.dump(replay(json.load(sys.stdin)), sys.stdout)"
    )
    result = subprocess.check_output(
        [sys.executable, "-B", "-c", runner, source],
        cwd=root,
        input=json.dumps(rows),
        text=True,
    )
    return json.loads(result)


def _save_baseline(ref, directory):
    with tempfile.TemporaryFile() as archive:
        subprocess.run(["git", "archive", ref], stdout=archive, check=True)
        archive.seek(0)
        with tarfile.open(fileobj=archive) as source:
            source.extractall(directory, filter="data")


def _outcome_digest(outcome):
    """Pin a historical outcome without publishing its query or topic."""
    encoded = json.dumps(
        outcome, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return sha256(encoded).hexdigest()


def _matches_expected(earlier, later, expected):
    if any(
        row["status"] == "clarification_required" and row["retrieval"]
        for row in (earlier, later)
    ):
        return False
    if expected is None:
        return earlier == later
    main_matches = (
        _outcome_digest(earlier) == expected["main_sha256"]
        if "main_sha256" in expected
        else earlier == expected["main"]
    )
    return earlier != later and main_matches and later == expected["candidate"]


def _check_results(before, after, expected):
    common = before.keys() & after.keys()
    missing = (before.keys() | after.keys() | expected.keys()) - common
    if missing:
        print(f"Replay cases missing on one or both sides: {sorted(missing)}")
    passed = not missing
    for case, earlier in before.items():
        if case not in common:
            continue
        later = after[case]
        exception = expected.get(case)
        if not _matches_expected(earlier, later, exception):
            if exception and "main_sha256" in exception:
                print(
                    f"{case} REGRESSION\n"
                    f"  main digest: {_outcome_digest(earlier)}\n"
                    f"  head digest: {_outcome_digest(later)}"
                )
            else:
                print(f"{case} REGRESSION\n  main: {earlier}\n  head: {later}")
            if exception is not None:
                print(f"  expected: {exception}")
            passed = False
        elif exception:
            print(f"{case} INTENTIONAL: {exception['reason']}")
    return passed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="origin/main")
    parser.add_argument(
        "--narratives",
        type=Path,
        required=True,
        help="40 tab-separated query and fake topic rows",
    )
    parser.add_argument(
        "--dialogues",
        type=Path,
        required=True,
        help="45 JSON id/query/model rows, null starts a session",
    )
    args = parser.parse_args()
    groups = []
    with redirect_stdout(sys.stderr):
        groups.append(
            _record_api(args.base, COORDINATED_TOPIC_TESTS, "topics")
        )
        groups.append(list(_narratives(args.narratives)))
        groups.append(list(_multi_turn(args.dialogues)))
        assert [len(group) for group in groups] == [22, 40, 45]
        groups.append(_record_api(args.base, None, "synthetic-api"))
        groups.append(_record_browser(args.base))
    rows = [row for group in groups for row in group]
    assert len({row["id"] for row in rows}) == len(rows)
    print(f"Replay group sizes: {[len(group) for group in groups]}")
    with tempfile.TemporaryDirectory() as baseline:
        _save_baseline(args.base, baseline)
        before = _run_revision(baseline, rows)
    after = _run_revision(Path.cwd(), rows)
    return 0 if _check_results(before, after, _expectations()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
