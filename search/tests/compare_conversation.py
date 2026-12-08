"""Replay the same fake-planner turns through main and the candidate.

Run with python -m search.tests.compare_conversation --help. The long-form
and multi-turn corpora are local inputs so private examples stay outside Git.
"""

import argparse
from collections import Counter
from contextlib import contextmanager, redirect_stdout
from copy import deepcopy
import io
from inspect import signature
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch


COORDINATED_TOPIC_TESTS = (
    "test_topic_completion_leaves_condition_clauses_out_of_retrieval",
    "test_topic_completion_preserves_applied_time_and_file_conditions",
    "test_topic_completion_leaves_alternatives_to_the_planner",
)

# Each row names one synthetic test, the case indices that differ, and the
# accepted direction. New differences fail the replay.
_INTENTIONAL_API = (
    (
        "too_many_format_mentions_preserve_committed_state",
        (1,),
        "ok",
        "clarification_required",
        "Stop over-budget format parsing while keeping committed state.",
    ),
    (
        "date_and_format_replacement_is_one_refinement",
        (1, 2),
        "clarification_required",
        "ok",
        "Apply the explicitly supplied year and format in one edit.",
    ),
    (
        "written_month_restores_both_bounds_and_keeps_formats",
        (1, 3),
        "ok",
        "ok",
        "Apply both endpoints of February 2024 and retain the file filters.",
    ),
    (
        "written_month_restores_both_bounds_and_keeps_formats",
        (2, 4, 5),
        "clarification_required",
        "ok",
        "Apply February 2024 and retain the file filters.",
    ),
    (
        "written_book_title_is_a_catalogue_lookup",
        (1,),
        "rejected",
        "ok",
        "Search the written book title without treating its year as a filter.",
    ),
    (
        "japanese_date_reaches_planning_as_civil_time",
        (1,),
        "clarification_required",
        "ok",
        "Convert the written Japanese era year to 1904.",
    ),
    (
        "japanese_era_applies_before_an_adjacent_topic",
        (1,),
        "clarification_required",
        "ok",
        "Recognize the Taisho date adjacent to the subject.",
    ),
    (
        "japanese_era_applies_before_an_adjacent_topic",
        (2,),
        "ok",
        "ok",
        "Apply the Taisho year even when 年 is omitted before the subject.",
    ),
    (
        "model_time_clear_requires_a_current_cancellation_clause",
        (1, 2, 3, 4, 5),
        "ok",
        "clarification_required",
        "Ask which coverage the user wants when clear is ungrounded.",
    ),
    (
        "carried_file_values_do_not_ground_the_opposite_group",
        (1, 2),
        "ok",
        "clarification_required",
        "Reject a planned file edit that reverses the carried group.",
    ),
    (
        "quotes_can_mark_a_format_operand_or_a_title",
        (1, 2),
        "ok",
        "ok",
        "Apply the explicitly quoted PDF or XLSX replacement.",
    ),
    (
        "explicit_format_continuation_protects_both_groups",
        (1, 2, 3),
        "ok",
        "ok",
        "Carry both explicitly retained format groups for the new subject.",
    ),
    (
        "joined_date_and_format_continuation",
        (1, 2, 3, 4),
        "ok",
        "ok",
        "Retain both dates and both file groups under the shared verb.",
    ),
    (
        "changed_planned_conditions_still_need_evidence",
        (3, 4),
        "ok",
        "clarification_required",
        "Reject a changed mode or direction in a restatement.",
    ),
    (
        "file_exclusion_evidence_preserves_direction_and_book_titles",
        (3, 4, 5, 6),
        "ok",
        "clarification_required",
        "Reject a title operand or a condition in the opposite group.",
    ),
    (
        "clear_replacement_requires_independent_group_evidence",
        (2,),
        "ok",
        "ok",
        "Apply the stated TSV replacement after removing the old exclusions.",
    ),
    (
        "clear_replacement_requires_independent_group_evidence",
        (3, 4, 5, 7),
        "ok",
        "clarification_required",
        "Reject an invented mode, direction or file filter after clear.",
    ),
    (
        "explicit_format_edits_with_politeness_or_any_format",
        (2, 3),
        "ok",
        "ok",
        "Honor quoted replacements and explicit format clears.",
    ),
    (
        "exclusion_restatement_cannot_be_the_only_include",
        (1, 2),
        "ok",
        "clarification_required",
        "Keep the retained exclusions out of the include group.",
    ),
    (
        "file_mentions_ground_only_their_stated_group",
        (1, 2),
        "ok",
        "clarification_required",
        "Reject an include supported only by explicit exclusion wording.",
    ),
    (
        "file_group_commands_override_a_stale_plan",
        (1, 2),
        "degraded",
        "ok",
        "Apply a closed file-filter clear and retain the other conditions.",
    ),
    (
        "file_group_commands_override_a_stale_plan",
        (3,),
        "ok",
        "ok",
        "Retain the stated include group when the plan changes it.",
    ),
    (
        "dated_replacement_accepts_the_same_quoted_format_operand",
        (1, 2),
        "degraded",
        "ok",
        "Apply the explicit year and quoted format together.",
    ),
    (
        "dated_replacement_accepts_the_same_quoted_format_operand",
        (3,),
        "ok",
        "ok",
        "Apply the quoted PDF replacement in the format clause.",
    ),
    (
        "short_year_with_lunar_subject_reaches_retrieval",
        (1,),
        "clarification_required",
        "ok",
        "Apply the ROC leap day and retain the lunar-culture subject.",
    ),
    (
        "clear_only_the_requested_file_group",
        (1, 2, 3),
        "ok",
        "ok",
        "Preserve all file conditions outside the explicitly cleared group.",
    ),
    (
        "nonaffirmative_or_open_date_does_not_override_keep",
        (2,),
        "ok",
        "ok",
        "Keep coverage when the date is part of a negative request.",
    ),
)

_INTENTIONAL_BROWSER = (
    (
        "format_parse_clarification_does_not_store_the_query",
        (1,),
        "ok",
        "clarification_required",
        "Ask a focused question for an over-budget format turn.",
    ),
    (
        "ordinal_answer_grounds_only_the_selected_format",
        (4,),
        "clarification_required",
        "ok",
        "Apply the saved choice and retain coverage and exclusions.",
    ),
    (
        "ordinal_answer_searches_the_pending_request_subject",
        (3, 7),
        "clarification_required",
        "ok",
        "Resume the pending subject with the verified PDF choice.",
    ),
    (
        "named_and_ordinal_answers_resume_an_explicit_format_choice",
        (2, 6, 9, 13),
        "ok",
        "clarification_required",
        "Re-ask when the planner omits the chosen format.",
    ),
    (
        "named_and_ordinal_answers_resume_an_explicit_format_choice",
        (10, 14, 17, 21),
        "clarification_required",
        "ok",
        "Retrieve with the verified PDF selection and the pending subject.",
    ),
    (
        "unsupported_option_reply_reasks_without_retrieval",
        (3,),
        "ok",
        "clarification_required",
        "Re-ask when the saved options cannot reconstruct a valid edit.",
    ),
)

INTENTIONAL_CHANGES = {
    f"{surface}/{method}/{index}": (before, after, reason)
    for surface, cases in (
        ("synthetic-api", _INTENTIONAL_API),
        ("synthetic-browser", _INTENTIONAL_BROWSER),
    )
    for method, indices, before, after, reason in cases
    for index in indices
}


def _record_api(base, names, group):
    from search.tests.test_conversation import ConversationHTTPTests

    rows = []
    counts = Counter()

    class RecordingTest(ConversationHTTPTests):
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
            return super().send(clarification=clarification, **body)

    selected = names or _added_methods(base, "test_conversation.py")
    _run_recording(RecordingTest, selected)
    return rows


def _added_methods(base, file):
    diff = subprocess.check_output(
        ["git", "diff", "-U0", base, "--", f"search/tests/{file}"],
        text=True,
    )
    return re.findall(r"^\+    def (test_\w+)\(", diff, re.M)


def _run_recording(test_class, names):
    suite = unittest.TestSuite(
        test_class(name) for name in names if hasattr(test_class, name)
    )
    report = io.StringIO()
    result = unittest.TextTestRunner(stream=report).run(suite)
    if not result.wasSuccessful():
        raise AssertionError(report.getvalue())


def _record_browser(base):
    from search.tests.test_search_web import WebHTTPTests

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

    selected = _added_methods(base, "test_search_web.py")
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
            }


@contextmanager
def _fake_model(backend, row):
    from search.api.conversation.contract import ModelTurnPlan, TurnPlan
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

    with (
        patch.object(backend, "call", call),
        patch("search.api.conversation.worker.ModelTransport"),
        patch("search.api.conversation.worker.LocalPlanner") as worker,
    ):
        worker.return_value.generate.return_value = {
            "status": "ok",
            "visible_output": json.dumps(model),
        }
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


def _replay_api(rows):
    from search.tests.test_conversation import ConversationHTTPTests

    test = ConversationHTTPTests()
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
            yield row["id"], _result(response, response.json(), test.backend)
    finally:
        test.doCleanups()


def _seed_browser(test, row):
    from search.api.conversation.contract import SearchState, TurnPlan

    if initial := row.get("initial"):
        item = test.store.get(test.token)
        item.state = SearchState.model_validate(initial["state"])
        item.pending = initial["pending"]
        if row.get("choice") and "clarification" in TurnPlan.model_fields:
            item.pending_choice = _browser_choice(row["choice"])


def _browser_choice(data):
    from search.api.conversation.contract import ClarificationOptions

    return ClarificationOptions.model_validate(data)


def _replay_browser(sessions):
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
                yield (
                    row["id"],
                    _result(response, body.get("result", {}), backend),
                )
        finally:
            test.doCleanups()


def _replay(rows):
    sessions = {}
    direct = []
    for row in rows:
        if session := row.get("session"):
            sessions.setdefault(session, []).append(row)
        else:
            direct.append(row)
    return dict([*_replay_api(direct), *_replay_browser(sessions)])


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


def _check_results(before, after):
    expected = set(INTENTIONAL_CHANGES)
    observed = set()
    for case, earlier in before.items():
        later = after[case]
        if earlier == later:
            continue
        statuses = earlier["status"], later["status"]
        allowed = INTENTIONAL_CHANGES.get(case)
        if allowed and allowed[:2] == statuses:
            observed.add(case)
            outcome = f"INTENTIONAL: {allowed[2]}"
        else:
            outcome = "REGRESSION"
        print(f"{case} {statuses[0]} -> {statuses[1]} {outcome}")
        if case not in observed:
            print(f"  main: {earlier}\n  head: {later}")
            observed.add(f"unexpected difference: {case}")
    missing = expected - observed
    if missing:
        print(f"Expected differences absent: {sorted(missing)}")
    return observed == expected and before.keys() == after.keys()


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
    return 0 if _check_results(before, after) else 1


if __name__ == "__main__":
    raise SystemExit(main())
