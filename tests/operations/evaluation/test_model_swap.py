"""Only invented requests and responses, including the one-space prefill."""

import json

import pytest

from depositarai.operations.evaluation import model_swap
from depositarai.serialization import canonical_json


def chat(case_id, text="甲乙"):
    return {
        "case_id": case_id,
        "case_digest": "c" * 64,
        "requests": ['{"question":"private","assistant":" "}'],
        "replies": [{"text": text}],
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
    for index in range(len(cases[0])):
        rows = [case[index] for case in cases]
        header = {
            "image_digest": ("a" if index < len(cases[0]) // 2 else "b") * 64,
            "model_digest": "f" * 64,
            "start_id": f"start-{index}",
            "request_count": sum(len(row["requests"]) for row in rows),
        }
        path = tmp_path / str(index)
        path.write_bytes(b"".join(map(canonical_json, [header, *rows])))
        paths.append(path)
    return paths


def test_dates_explain_a_possible_change_even_with_equal_requests(tmp_path):
    paths = files(tmp_path, [[chat("same")] * 6])
    days = ["2026-12-01"] * 3 + ["2026-12-02"] * 3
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
        ([day] * 6, False),
        ([day] * 5 + [None], None),
        ([day, "2026-12-02", day, None, day, day], True),
    ):
        rows = [{**case, "capture_date": d} for d in days]
        [result] = model_swap.compare(files(tmp_path, [rows]))
        assert result["different_dates"] is expected


def test_four_marks_keep_the_replies_private(tmp_path, capsys):
    old = chat("old")
    new = chat("new")
    paths = files(
        tmp_path,
        [
            [chat("same")] * 6,
            [old, chat("old", "甲"), old, old, old, old],
            [new, new, new, new, new, chat("new", "甲丙")],
            [chat("error")] * 5 + [{**chat("error"), "failed": True}],
        ],
    )
    assert model_swap.main(list(map(str, paths))) == 1
    output = capsys.readouterr().out
    assert "private" not in output and "甲" not in output
    images, *lines, total, action = output.splitlines()
    assert json.loads(images) == {
        "old_image_digest": "a" * 64,
        "new_image_digest": "b" * 64,
    }
    assert json.loads(total) == {
        "wording_changed": 0,
        "unreadable_before": 0,
        "unreadable_after": 0,
    }
    assert action == (
        "Something changed. Go back, unless the notes of this release "
        "name this change."
    )
    rows = list(map(json.loads, lines))
    assert [row["mark"] for row in rows] == [
        "same",
        "old_differs",
        "new_differs",
        "failed",
    ]
    assert rows[2]["first_character"] == 2
    assert rows[2]["run"] == 6
    assert [row["matching_starts"] for row in rows] == [3, 3, 2, 0]


def test_wording_changes_count_only_unmatched_variants(tmp_path, capsys):
    decision = {"choice": 1, "citations": [2]}
    base = {**chat("one"), "decision": decision}
    other = {**chat("one", "丙"), "decision": decision}
    paths = files(tmp_path, [[base, other, base, base, other, base]])
    assert model_swap.main(list(map(str, paths))) == 0
    assert model_swap.compare(paths)[0]["mark"] == "old_differs"
    assert model_swap.compare(paths)[0]["wording_changed"] == 0
    paths = files(tmp_path, [[base, base, base, base, base, other]])
    assert model_swap.main(list(map(str, paths))) == 0
    output = capsys.readouterr().out
    assert json.loads(output.splitlines()[-2])["wording_changed"] == 1
    assert "丙" not in output


@pytest.mark.parametrize("change", [{"choice": 2}, {"citations": [3]}])
def test_each_new_start_must_repeat_an_earlier_decision(tmp_path, change):
    decision = {"choice": 1, "citations": [2]}
    base = {**chat("one"), "decision": decision}
    changed = {**base, "decision": decision | change}
    paths = files(tmp_path, [[base, base, base, changed, changed, changed]])
    assert model_swap.main(list(map(str, paths))) == 1
    for new in ([changed, base, base], [base, changed, changed]):
        paths = files(tmp_path, [[base, base, base, *new]])
        assert model_swap.main(list(map(str, paths))) == 1
    paths = files(tmp_path, [[base, changed, base, base, changed, base]])
    assert model_swap.main(list(map(str, paths))) == 0


def test_three_prompts_can_repeat_an_earlier_choice(tmp_path):
    base = {**chat("one"), "decision": {"choice": 1}}
    second = {**base, "decision": {"choice": 2}}
    third = {**base, "decision": {"choice": 3}}
    paths = files(tmp_path, [[base, second, third, third, third, third]])
    assert model_swap.main(list(map(str, paths))) == 0


def test_an_exact_repeat_needs_no_decision_or_change_of_wording(tmp_path):
    base = chat("one")
    paths = files(tmp_path, [[base] * 6])
    assert model_swap.main(list(map(str, paths))) == 0
    changed = chat("one", "丙")
    paths = files(tmp_path, [[base, changed, base, changed, changed, base]])
    [row] = model_swap.compare(paths)
    assert row["mark"] == "old_differs"
    assert row["wording_changed"] == 0
    assert row["within_tolerance"]


def test_wording_counts_only_changed_replies(tmp_path):
    base = {**chat("one"), "decision": {"choice": 1}}
    base["requests"] *= 2
    base["replies"] *= 2
    other = {**base, "replies": [{"text": "甲"}, {"text": "乙"}]}
    mixed = {**base, "replies": [base["replies"][0], {"text": "丙"}]}
    paths = files(tmp_path, [[base, base, base, base, mixed, mixed]])
    [row] = model_swap.compare(paths)
    assert row["wording_changed"] == 2
    assert row["request"] == 2
    paths = files(tmp_path, [[base, other, base, base, base, mixed]])
    [row] = model_swap.compare(paths)
    assert row["wording_changed"] == 1
    assert row["within_tolerance"]


def test_two_images_and_a_complete_set_of_starts_are_required(tmp_path):
    paths = files(tmp_path, [[chat("one")] * 6])
    with pytest.raises(ValueError, match="6 runs"):
        model_swap.compare(paths[:5])
    for path in paths[3:]:
        header, case = map(json.loads, path.read_text().splitlines())
        header["image_digest"] = "a" * 64
        path.write_bytes(canonical_json(header) + canonical_json(case))
    with pytest.raises(ValueError, match="run 4 image_digest"):
        model_swap.compare(paths)
    paths = files(tmp_path, [[rank("one", {"a": 1, "b": 0}, ["a"])] * 4])
    for path in paths[2:]:
        header, case = map(json.loads, path.read_text().splitlines())
        header["image_digest"] = "a" * 64
        path.write_bytes(canonical_json(header) + canonical_json(case))
    with pytest.raises(ValueError, match="run 3 image_digest"):
        model_swap.compare(paths)


def test_a_reply_that_ends_early_is_a_change(tmp_path):
    base = chat("prefix")
    other = chat("prefix", "甲")
    [row] = model_swap.compare(
        files(tmp_path, [[base, base, base, other, other, other]])
    )
    assert not row["within_tolerance"]
    assert row["first_character"] == 2


def twice(case, first="丙"):
    """The planner asked again, so its second request has another text."""
    return {
        **case,
        "requests": [*case["requests"], '{"second_try":"unusable"}'],
        "replies": [{"text": first}, *case["replies"]],
    }


def test_a_second_request_of_the_planner_counts_as_wording(tmp_path):
    once = {**chat("one"), "decision": {"choice": 1}}
    again = twice(once)
    for runs, changed in (
        ([once, once, once, again, once, once], 2),
        ([once, again, once, once, once, once], 0),
        ([again, again, again, once, once, once], 6),
        ([once, again, again, again, again, once], 0),
    ):
        paths = files(tmp_path, [runs])
        assert model_swap.main(list(map(str, paths))) == 0
        [row] = model_swap.compare(paths)
        assert row["wording_changed"] == changed
    # A longer list of replies is a change, even if the first ones agree.
    more = twice(once, "甲乙")
    [row] = model_swap.compare(files(tmp_path, [[once] * 5 + [more]]))
    assert (row["mark"], row["replies"]) == ("new_differs", 2)


def test_more_unreadable_first_replies_are_a_change(tmp_path, capsys):
    """The second try gives the right answer, but the visitor waits."""
    once = {**chat("one"), "decision": {"choice": 1}}
    again = {**twice(once), "unreadable": True}
    for runs, counts, status in (
        ([once, once, once, again, once, once], (0, 1), 1),
        ([again, once, once, again, again, once], (1, 2), 1),
        ([again, once, once, once, once, again], (1, 1), 0),
        ([again, again, again, once, once, once], (3, 0), 0),
    ):
        paths = files(tmp_path, [runs])
        assert model_swap.main(list(map(str, paths))) == status
        total = json.loads(capsys.readouterr().out.splitlines()[-2])
        assert counts == (
            total["unreadable_before"],
            total["unreadable_after"],
        )


def test_a_person_sees_refusals_that_an_earlier_start_allows(tmp_path, capsys):
    """One old refusal allows three new ones, so the counts must show it."""
    answered = {**chat("one"), "refused": False, "correct": True}
    refused = {**chat("one", "丙"), "refused": True, "correct": False}
    old = [refused, answered, answered]
    paths = files(tmp_path, [[*old, *[refused] * 3]])
    assert model_swap.main(list(map(str, paths))) == 0
    row, total = map(json.loads, capsys.readouterr().out.splitlines()[1:3])
    counts = {
        "refused_before": 1,
        "correct_before": 2,
        "refused_after": 3,
        "correct_after": 0,
    }
    assert counts.items() <= row.items()
    assert counts.items() <= total.items()
    # No start refused it before, so this is a change.
    paths = files(tmp_path, [[*[answered] * 3, *[refused] * 3]])
    assert model_swap.main(list(map(str, paths))) == 1


def test_a_start_without_a_label_leaves_the_refusals_unknown(tmp_path, capsys):
    """Without it, three refusals before and two after would look better."""
    marked, plain = (
        {**chat(name), "refused": True} for name in ("one", "two")
    )
    missing = chat("two")
    failed = {**plain, "failed": True}
    for last, status in ((missing, 0), (failed, 1)):
        paths = files(tmp_path, [[marked] * 6, [*[plain] * 5, last]])
        assert model_swap.main(list(map(str, paths))) == status
        whole, _, total = map(
            json.loads, capsys.readouterr().out.splitlines()[1:4]
        )
        assert (whole["refused_before"], whole["refused_after"]) == (3, 3)
        assert "refused_labels_before" not in whole
        assert total["refused_before"] == total["refused_after"] == "unknown"
        assert total["refused_labels_before"] == 6
        assert total["refused_labels_after"] == 5
        assert not any(name.startswith("correct") for name in total)


def test_every_request_to_the_reranker_must_be_the_same(tmp_path):
    base = rank("one", {"a": 1, "b": 0}, ["a"])
    base["requests"] = [
        json.dumps({"query": "q", "passages": [text]}) for text in "xy"
    ]
    other = {**base, "requests": [base["requests"][0]] * 2}
    paths = files(tmp_path, [[base, base, base, other]])
    with pytest.raises(ValueError, match="run 4 case 1 requests"):
        model_swap.compare(paths)
    # Scores that never came are a failure, not another question.
    failed = {**base, "ranking": None, "failed": True}
    for runs in ([base, base, base, failed], [failed, base, base, base]):
        paths = files(tmp_path, [runs, [{**base, "case_id": "two"}] * 4])
        assert model_swap.main(list(map(str, paths))) == 1
        assert model_swap.compare(paths)[0]["mark"] == "failed"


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
    paths = files(tmp_path, [[base, close, base, base]])
    assert model_swap.compare(paths)[0]["mark"] == "old_differs"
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
    paths = files(
        tmp_path, [[base, base, base, base, base, {**base, **change}]]
    )
    assert model_swap.main(list(map(str, paths))) == 2
    output = capsys.readouterr()
    assert not output.out
    assert reason in output.err and "6" in output.err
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
    paths = files(tmp_path, [[chat("one")] * 6])
    lines = paths[5].read_bytes().splitlines()
    header = {**json.loads(lines[0]), field: value}
    paths[5].write_bytes(canonical_json(header) + lines[1] + b"\n")
    with pytest.raises(ValueError, match=field):
        model_swap.compare(paths)


def test_different_starts_and_unique_cases_are_required(tmp_path):
    base = chat("one")
    paths = files(tmp_path, [[base] * 6, [base] * 6])
    with pytest.raises(ValueError, match="case_id"):
        model_swap.compare(paths)
    paths = files(tmp_path, [[base] * 6])
    for path in paths[3:]:
        header, case = map(json.loads, path.read_text().splitlines())
        header["image_digest"] = "a" * 64
        path.write_bytes(canonical_json(header) + canonical_json(case))
    with pytest.raises(ValueError, match="run 4 image_digest"):
        model_swap.compare(paths)


def test_cache_and_missing_replies_cannot_pass(tmp_path):
    base = chat("one")
    for bad in (
        {**base, "cache_hits": 1},
        {**base, "replies": []},
        {**base, "replies": [{"text": " "}]},
        {**base, "replies": base["replies"] * 2},
        {**base, "requests": []},
    ):
        paths = files(tmp_path, [[base, base, base, base, base, bad]])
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
    paths = files(tmp_path, [[missing, base, base, base, base, changed]])
    with pytest.raises(ValueError, match="run 6 case 1 requests"):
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
    [row] = model_swap.compare(paths)
    assert row["run"] == 4 and row["decision_changed"] is True
    assert row["first_ten_changed"] is False
    assert row["max_score_delta"] == 0


def test_a_reranker_needs_two_starts_per_image(tmp_path, capsys):
    base = rank("one", {"a": 1, "b": 0}, ["a"])
    paths = files(tmp_path, [[base] * 6])
    with pytest.raises(ValueError, match="4 runs"):
        model_swap.compare(paths)
    paths = files(tmp_path, [[base] * 4])
    assert model_swap.main(list(map(str, paths))) == 0
    images, line, _, action = capsys.readouterr().out.splitlines()
    assert json.loads(images)["old_image_digest"] == "a" * 64
    row = json.loads(line)
    assert row["mark"] == "same"
    assert row["max_score_delta"] == 0
    for field in (
        "order_changed",
        "first_ten_changed",
        "shown_order_changed",
        "relevance_changed",
        "decision_changed",
    ):
        assert row[field] is False
    assert action == "Continue the release."
    moved = rank("one", {"a": 1, "b": -1}, ["a"])
    paths = files(tmp_path, [[base, base, base, moved]])
    assert model_swap.main(list(map(str, paths))) == 1


def test_passages_must_be_a_list(tmp_path):
    base = rank("one", {"a": 1, "b": 0}, ["a"])
    base["requests"] = ['{"passages":"ab"}']
    paths = files(tmp_path, [[base] * 4])
    assert model_swap.compare(paths)[0]["mark"] == "failed"


@pytest.mark.parametrize("count", [1, 4, 5, 7])
def test_a_language_model_needs_six_runs(tmp_path, count):
    paths = files(tmp_path, [[chat("one")] * count])
    with pytest.raises(ValueError, match="6 runs"):
        model_swap.compare(paths)


@pytest.mark.parametrize("value", [1.0, True])
def test_a_decision_keeps_json_types(tmp_path, value):
    base = {**chat("one"), "decision": {"choices": [1]}}
    changed = {**base, "decision": {"choices": [value]}}
    paths = files(tmp_path, [[base] * 3 + [changed] * 3])
    [row] = model_swap.compare(paths)
    assert row["mark"] == "new_differs"
    assert row["matching_starts"] == 0
    assert not row["within_tolerance"]


def test_each_reranker_request_must_fit_the_wire_contract(tmp_path):
    base = rank("one", {"a": 1, "b": 0}, ["a"])
    for payload in (
        {"passages": ["x"]},
        {"query": "", "passages": ["x"]},
        {"query": "q", "passages": [1]},
        {"query": "q", "passages": ["x"], "other": 1},
    ):
        requests = [
            json.dumps({"query": "q", "passages": ["y"]}),
            json.dumps(payload),
        ]
        bad = {**base, "requests": requests}
        [row] = model_swap.compare(files(tmp_path, [[bad] * 4]))
        assert row["mark"] == "failed"


def test_a_score_keeps_its_json_number_type(tmp_path):
    base = rank("one", {"a": 1, "b": 0}, ["a"])
    changed = rank("one", {"a": 1.0, "b": 0}, ["a"])
    [row] = model_swap.compare(files(tmp_path, [[base, base, base, changed]]))
    assert row["mark"] == "new_differs"
    assert row["max_score_delta"] == 0


def test_a_changed_decision_cannot_hide_a_changed_order(tmp_path):
    base = {**rank("one", {"a": 1, "b": 0}, ["a"]), "decision": {"ok": 1}}
    changed = {
        **rank("one", {"a": 0, "b": 1}, ["a"]),
        "decision": {"ok": True},
    }
    [row] = model_swap.compare(files(tmp_path, [[base, base, changed, base]]))
    assert row["decision_changed"] and row["first_ten_changed"]
    assert row["max_score_delta"] == 1
    assert not row["within_tolerance"]


def test_the_first_ten_are_checked_on_both_new_starts(tmp_path):
    scores = {str(i): 20 - i for i in range(12)}
    base = rank("one", scores, ["0"])
    base["requests"] = [json.dumps({"query": "q", "passages": ["x"] * 12})]
    for position in (9, 10):
        moved = scores.copy()
        a, b = str(position), str(position + 1)
        moved[a], moved[b] = moved[b], moved[a]
        changed = rank("one", moved, ["0"])
        changed["requests"] = base["requests"]
        paths = files(tmp_path, [[base, base, base, changed]])
        [row] = model_swap.compare(paths)
        assert row["order_changed"]
        assert row["first_ten_changed"] is (position == 9)
        assert not row["shown_order_changed"]
        assert not row["relevance_changed"]
        assert not row["decision_changed"]
        assert row["max_score_delta"] == 1


def test_the_counts_are_those_of_the_limits_for_a_named_change(
    tmp_path, capsys
):
    """Another order of the same ten datasets isn't another first ten."""
    names = [str(i) for i in range(12)]
    scores = {name: 5 - i / 100 for i, name in enumerate(names)}
    low = {**scores, "11": -20}
    ranked = [
        scores,
        {**scores, "0": scores["1"], "1": scores["0"]},
        {**scores, "4": scores["5"], "5": scores["4"]},
        {**scores, "9": scores["10"], "10": scores["9"]},
        {**scores, "10": -20, "11": -20},
        # One dataset leaves the relevant ones, and another one joins them.
        {**scores, "10": -20},
    ]
    before = [scores] * 5 + [low]
    cases = []
    for number, pair in enumerate(zip(before, ranked, strict=True)):
        old, new = (
            rank(
                f"q{number}",
                values,
                sorted(values, key=values.get, reverse=True)[:10],
            )
            for values in pair
        )
        for case in (old, new):
            body = {"query": "q", "passages": ["x"] * len(names)}
            case["requests"] = [json.dumps(body)]
        cases.append([old, old, old, new])
    paths = files(tmp_path, cases)
    assert model_swap.main(list(map(str, paths))) == 1
    counts = json.loads(capsys.readouterr().out.splitlines()[-2])
    assert counts == {
        "rankings": 6,
        "first_result_changed": 1,
        "first_ten_replaced": 1,
        "shown_order_changed": 3,
        "shown_first_changed": 1,
        "shown_ten_replaced": 1,
        "relevance_crossed": 4,
        "scores": 72,
        "max_score_delta": 24.9,
    }


def test_a_dataset_that_two_starts_move_counts_once(tmp_path, capsys):
    """Otherwise the count would depend on which start moved which one."""
    base = {"a": 0, "b": -7.9999, "c": -7.9999}
    old, one, two = (
        rank("one", {**base, **changes}, ["a", "b", "c"])
        for changes in ({}, {"b": -9}, {"c": -9})
    )
    body = json.dumps({"query": "q", "passages": ["x"] * 3})
    for case in (old, one, two):
        case["requests"] = [body]
    for after, crossed in (([one, two], 2), ([one, one], 1)):
        paths = files(tmp_path, [[old, old, *after]])
        assert model_swap.main(list(map(str, paths))) == 1
        counts = json.loads(capsys.readouterr().out.splitlines()[-2])
        assert counts["relevance_crossed"] == crossed


def test_two_kinds_of_models_are_never_compared_together(tmp_path, capsys):
    """Each has other rules about the starts of the old image."""
    ranking = rank("one", {"a": 1, "b": 0}, ["a"])
    replies = [chat("two"), chat("two"), chat("two", "丙"), chat("two")]
    both = {**ranking, "replies": [{"text": "reply"}]}
    for cases in (
        [[ranking] * 4, replies],
        [[ranking] * 6, [chat("two")] * 6],
        [[both] * 4],
    ):
        paths = files(tmp_path, cases)
        assert model_swap.main(list(map(str, paths))) == 2
        output = capsys.readouterr()
        assert not output.out
        assert "a language model with a reranker" in output.err


def test_another_order_on_the_page_counts_with_the_same_scores(
    tmp_path, capsys
):
    """The search puts a place that it can't confirm behind the others."""
    old = rank("one", {"a": 1, "b": 0.7}, ["b", "a"])
    new = rank("one", {"a": 1, "b": 0.6995}, ["a", "b"])
    paths = files(tmp_path, [[old, old, new, new]])
    assert model_swap.main(list(map(str, paths))) == 1
    counts = json.loads(capsys.readouterr().out.splitlines()[-2])
    assert counts["first_result_changed"] == 0
    assert counts["shown_order_changed"] == 1
    assert counts["shown_first_changed"] == 1
    assert counts["shown_ten_replaced"] == 0
    assert counts["max_score_delta"] == 0.0005


def test_a_page_can_change_its_first_ten_without_the_scores(tmp_path, capsys):
    """The search can swap the places ten and eleven on its page."""
    scores = {str(i): 5 - i / 100 for i in range(12)}
    order = list(scores)
    swapped = [*order[:9], order[10], order[9], order[11]]
    old, new = (rank("one", scores, shown) for shown in (order, swapped))
    body = json.dumps({"query": "q", "passages": ["x"] * len(scores)})
    old["requests"] = new["requests"] = [body]
    paths = files(tmp_path, [[old, old, new, new]])
    assert model_swap.main(list(map(str, paths))) == 1
    counts = json.loads(capsys.readouterr().out.splitlines()[-2])
    assert counts["first_ten_replaced"] == 0
    assert counts["shown_first_changed"] == 0
    assert counts["shown_ten_replaced"] == 1
