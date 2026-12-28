"""Only invented requests and responses, including the one-space prefill."""

import json

import pytest

from depositarai.operations.evaluation import model_swap
from depositarai.serialization import canonical_json


def chat(case_id, text="甲乙", tokens=("甲", "乙")):
    return {
        "case_id": case_id,
        "case_digest": "c" * 64,
        "requests": ['{"question":"private","assistant":" "}'],
        "replies": [{"text": text, "tokens": list(tokens)}],
    }


def rank(case_id, scores, shown):
    return {
        "case_id": case_id,
        "case_digest": "d" * 64,
        "requests": ['{"query":"private","passages":["x","y"]}'],
        "ranking": {
            "scores": scores,
            "order": sorted(scores, key=scores.get, reverse=True),
            "shown": shown,
        },
    }


def files(tmp_path, cases):
    paths = []
    for index in range(4):
        rows = [case[index] for case in cases]
        header = {
            "image_digest": ("a" if index < 2 else "b") * 64,
            "model_digest": "f" * 64,
            "start_id": f"start-{index}",
            "request_count": sum(len(row["requests"]) for row in rows),
        }
        path = tmp_path / str(index)
        path.write_bytes(b"".join(map(canonical_json, [header, *rows])))
        paths.append(path)
    return paths


def test_dates_explain_a_possible_change_even_with_equal_requests(tmp_path):
    paths = files(tmp_path, [[chat("same")] * 4])
    days = ["2026-12-01", "2026-12-01", "2026-12-02", "2026-12-03"]
    for path, day in zip(paths, days, strict=True):
        header, case = map(json.loads, path.read_text().splitlines())
        header["capture_date"] = day
        path.write_bytes(canonical_json(header) + canonical_json(case))
    [row] = model_swap.compare(paths)
    assert row["mark"] == "same"
    assert row["capture_dates"] == days
    assert row["different_dates"] is True

    # A recording may span midnight. Each case takes its own day.
    header, case = map(json.loads, paths[0].read_text().splitlines())
    case["capture_date"] = "2026-12-02"
    paths[0].write_bytes(canonical_json(header) + canonical_json(case))
    [row] = model_swap.compare(paths)
    assert row["capture_dates"][0] == "2026-12-02"


def test_date_comparison_distinguishes_unknown_from_same(tmp_path):
    day = "2026-12-01"
    case = {**chat("one"), "capture_date": day}
    for days, expected in (
        ([day] * 4, False),
        ([day, day, day, None], None),
        ([day, "2026-12-02", day, None], True),
    ):
        rows = [{**case, "capture_date": d} for d in days]
        [result] = model_swap.compare(files(tmp_path, [rows]))
        assert result["different_dates"] is expected


def test_four_marks_and_private_first_token(tmp_path, capsys):
    old = chat("old")
    new = chat("new")
    paths = files(
        tmp_path,
        [
            [chat("same")] * 4,
            [old, chat("old", "甲", ["甲"]), old, old],
            [new, new, new, chat("new", "甲丙", ["甲", "丙"])],
            [chat("error")] * 3 + [{**chat("error"), "failed": True}],
        ],
    )
    assert model_swap.main(list(map(str, paths))) == 1
    output = capsys.readouterr().out
    assert "private" not in output and "甲" not in output
    *lines, action = output.splitlines()
    assert action == "Return to the previous release."
    rows = list(map(json.loads, lines))
    assert [row["mark"] for row in rows] == [
        "same",
        "old_differs",
        "new_differs",
        "failed",
    ]
    assert rows[2]["first_token"] == 2
    assert rows[2]["run"] == 4


def test_prefix_and_missing_token_evidence(tmp_path):
    base = chat("prefix")
    other = chat("prefix", "甲", ["甲"])
    rows = model_swap.compare(files(tmp_path, [[base, base, other, other]]))
    assert rows[0]["first_token"] == 2
    other["replies"] = [{"text": "甲"}]
    rows = model_swap.compare(files(tmp_path, [[base, base, other, other]]))
    assert rows[0]["first_token"] is None
    assert rows[0]["first_character"] == 2


def test_reranker_checks_shown_order_and_cutoff(tmp_path):
    first = rank("order", {"a": 1, "b": 0}, ["a", "b"])
    second = rank("order", {"a": 0, "b": 1}, ["b", "a"])
    before = rank("cutoff", {"a": 0, "b": -7.9999}, ["a", "b"])
    after = rank("cutoff", {"a": 0.0002, "b": -7.9999}, ["a", "b"])
    rows = model_swap.compare(
        files(
            tmp_path,
            [[first, first, second, second], [before, before, after, after]],
        )
    )
    assert rows[0]["shown_order_changed"] is True
    assert rows[1]["shown_order_changed"] is False
    assert rows[1]["relevance_changed"] is True
    assert rows[1]["within_tolerance"] is False


def test_score_limit_across_both_candidate_runs(tmp_path, capsys):
    base = rank("score", {"a": 0, "b": -1}, ["a", "b"])
    close = rank("score", {"a": 0.001, "b": -1}, ["a", "b"])
    far = rank("score", {"a": 0.0011, "b": -1}, ["a", "b"])
    paths = files(tmp_path, [[base, base, close, close]])
    assert model_swap.main(list(map(str, paths))) == 0
    assert capsys.readouterr().out.endswith("Continue the release.\n")
    paths = files(tmp_path, [[base, base, close, far]])
    assert model_swap.main(list(map(str, paths))) == 1


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"case_id": "other"}, "case_id"),
        ({"case_digest": "e" * 64}, "case_digest"),
        ({"requests": ['{"question":"private","assistant":""}']}, "requests"),
    ],
)
def test_refuses_different_inputs(tmp_path, capsys, change, reason):
    base = chat("one")
    paths = files(tmp_path, [[base, base, base, {**base, **change}]])
    assert model_swap.main(list(map(str, paths))) == 2
    output = capsys.readouterr()
    assert not output.out
    assert reason in output.err and "4" in output.err
    assert "private" not in output.err


@pytest.mark.parametrize(
    "field,value",
    [
        ("start_id", "start-0"),
        ("image_digest", "a" * 64),
        ("model_digest", "e" * 64),
        ("request_count", 0),
        ("request_count", 2),
    ],
)
def test_refuses_mixed_or_reused_evidence(tmp_path, field, value):
    paths = files(tmp_path, [[chat("one")] * 4])
    lines = paths[3].read_bytes().splitlines()
    header = {**json.loads(lines[0]), field: value}
    paths[3].write_bytes(canonical_json(header) + lines[1] + b"\n")
    with pytest.raises(ValueError, match=field):
        model_swap.compare(paths)


def test_different_starts_and_unique_cases_are_required(tmp_path):
    base = chat("one")
    paths = files(tmp_path, [[base] * 4, [base] * 4])
    with pytest.raises(ValueError, match="case_id"):
        model_swap.compare(paths)
    paths = files(tmp_path, [[base] * 4])
    for path in paths[2:]:
        header, case = map(json.loads, path.read_text().splitlines())
        header["image_digest"] = "a" * 64
        path.write_bytes(canonical_json(header) + canonical_json(case))
    with pytest.raises(ValueError, match="run 3 image_digest"):
        model_swap.compare(paths)


def test_cache_and_missing_replies_cannot_pass(tmp_path):
    base = chat("one")
    for bad in (
        {**base, "cache_hits": 1},
        {**base, "replies": []},
        {**base, "replies": [{"text": "甲乙", "tokens": ["甲"]}]},
        {**base, "requests": []},
    ):
        paths = files(tmp_path, [[base, base, base, bad]])
        assert model_swap.compare(paths)[0]["mark"] == "failed"


def test_candidate_repeat_changes_only_the_page(tmp_path):
    base = rank("page", {"a": 1, "b": 0}, ["a", "b"])
    near = rank("page", {"a": 1, "b": 0.0005}, ["a", "b"])
    page = rank("page", {"a": 1, "b": 0}, ["b", "a"])
    paths = files(tmp_path, [[base, base, near, page]])
    row = model_swap.compare(paths)[0]
    assert row["shown_order_changed"] is True
    assert row["order_changed"] is False
    assert row["max_score_delta"] == 0.0005
    assert row["within_tolerance"] is False


def test_missing_first_call_cannot_hide_a_prompt_change(tmp_path):
    base = chat("one")
    missing = {**base, "requests": [], "replies": [], "failed": True}
    changed = {**base, "requests": ["different"]}
    paths = files(tmp_path, [[missing, base, base, changed]])
    with pytest.raises(ValueError, match="run 4 case 1 requests"):
        model_swap.compare(paths)


def test_incomplete_reranker_coverage_is_a_failure(tmp_path):
    base = rank("one", {"a": 1, "b": 0}, ["a"])
    short = rank("one", {"a": 1}, ["a"])
    paths = files(tmp_path, [[short] * 4])
    assert model_swap.compare(paths)[0]["mark"] == "failed"
    paths = files(tmp_path, [[base, base, base, short]])
    assert model_swap.compare(paths)[0]["mark"] == "failed"


def test_complete_ranking_requires_one_finite_score_per_passage(tmp_path):
    base = rank("one", {"a": 1, "b": 0}, ["a"])
    for change in (
        {"shown": ["a", "a"]},
        {"order": ["a", "a", "b"]},
        {"order": ["a", "a"]},
    ):
        bad = {**base, "ranking": {**base["ranking"], **change}}
        assert (
            model_swap.compare(files(tmp_path, [[bad] * 4]))[0]["mark"]
            == "failed"
        )
    mixed = {**base, "replies": [{"text": "reply"}]}
    assert (
        model_swap.compare(files(tmp_path, [[mixed] * 4]))[0]["mark"]
        == "failed"
    )
    invalid = model_swap.Ranking.model_validate(
        {**base["ranking"], "scores": {"a": float("inf"), "b": 0}}
    )
    assert not invalid.complete(base["requests"])


def test_only_the_last_start_can_change_the_page(tmp_path):
    base = rank("one", {"a": 0, "b": -9}, ["a", "b"])
    page = rank("one", {"a": 0, "b": -9}, ["a"])
    [row] = model_swap.compare(files(tmp_path, [[base, base, base, page]]))
    assert row["mark"] == "new_differs"
    assert row["shown_order_changed"]
    assert not row["within_tolerance"]
    ranking = model_swap.Ranking.model_validate(
        {**base["ranking"], "scores": {"a": 0, "b": -8}}
    )
    assert ranking.relevant() == ["a", "b"]


def test_a_ranking_decision_must_agree_on_the_fourth_start(tmp_path):
    base = rank("one", {"a": 1, "b": 0}, ["a"])
    changed = {**base, "decision": {"include": False}}
    paths = files(tmp_path, [[base, base, base, changed]])
    assert model_swap.main(list(map(str, paths))) == 1


def test_passages_must_be_a_list(tmp_path):
    base = rank("one", {"a": 1, "b": 0}, ["a"])
    base["requests"] = ['{"passages":"ab"}']
    paths = files(tmp_path, [[base] * 4])
    assert model_swap.compare(paths)[0]["mark"] == "failed"
