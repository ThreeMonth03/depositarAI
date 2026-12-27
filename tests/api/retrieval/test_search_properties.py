"""Check the index, the verification pass and the cards on the same rows."""

import asyncio
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from depositarai.api.retrieval import index, query
from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.retrieval.pins import pin_first
from depositarai.api.retrieval.ranking import ordered_rows
from depositarai.api.retrieval.retrieval_backend import facet_rows
from depositarai.api.retrieval.schemas import RetrievalRequest
from depositarai.api.shared.config import Settings
from depositarai.api.shared.identifiers import (
    public_key_index,
    verified_public_keys,
)
from depositarai.catalog.choices import CHOICES
from depositarai.conditions import index_fields
from depositarai.conditions.predicates import combine
from depositarai.conditions.query import validate_conditions
from depositarai.query_text import checked_message
from tests.support.dataset_fixtures import (
    RetrievalFixture,
    formats,
    report,
    result,
)
from tests.support.sealed_catalog_fixture import evaluate
from tests.support.web_fixture import (
    CATALOG_METADATA,
    CATALOG_QUERY_IDS,
    CATALOG_TOPIC,
    Backend,
    catalog_bundle,
)

IDS = CATALOG_QUERY_IDS[CATALOG_TOPIC]
ROWS = {key: CATALOG_METADATA[key] for key in IDS}
BUNDLE = catalog_bundle(ROWS)
SETTINGS = Settings("a" * 40, "b" * 64, Path("catalog"), Path("unused"), False)


def _group(values, modes=("any",)):
    return st.tuples(
        st.permutations(values),
        st.integers(0, min(3, len(values))),
        st.sampled_from(modes),
    ).map(
        lambda args: formats(
            args[0][: args[1]],
            args[2] if args[1] > 1 else "any",
            args[0][args[1] : args[1] + 1],
        )
    )


def _conditions():
    fields = {
        choice.name: _group(
            sorted({v for row in ROWS.values() for v in choice.values(row)})
        )
        for choice in CHOICES
    }
    kinds = sorted({row["resource_formats"][0] for row in ROWS.values()})
    fields["formats"] = _group(kinds, ("any", "all"))
    fields["time"] = st.sampled_from(
        [
            {"start": "2023", "end": "2023"},
            {"start": "2024-02", "end": "2024-02"},
            {"start": "2024", "end": None},
        ]
    )
    return st.fixed_dictionaries({}, optional=fields)


def _verdicts(conditions):
    return {
        key: index.condition_parts(key, row, conditions, None)
        for key, row in ROWS.items()
    }


def _retained(conditions, withdrawn):
    client = index.IndexClient.__new__(index.IndexClient)
    client.by_id = ROWS
    client.excluded = withdrawn | index.outside_choices(
        BUNDLE, validate_conditions(conditions)
    )
    filters = [query.condition_filter(conditions)]
    if client.dataset_filter:
        filters.append(client.dataset_filter)
    kept = set()
    for key, row in ROWS.items():
        meta = index_fields.metadata(row, BUNDLE.bundle_id)
        flat = {f"{index_fields.FIELD}.{k}": v for k, v in meta.items()}
        if all(evaluate(f, flat | {"_id": key}) for f in filters):
            kept.add(key)
    return kept


@settings(max_examples=32)
@given(
    conditions=_conditions(),
    withdrawn=st.sets(st.sampled_from(IDS)),
    data=st.data(),
)
def test_conjunction_is_order_independent_and_only_narrows(
    conditions, withdrawn, data
):
    previous = set(IDS) - withdrawn
    prefix = {}
    for name in data.draw(st.permutations(list(conditions))):
        prefix[name] = conditions[name]
        parts = _verdicts(prefix)
        reverse = dict(reversed(prefix.items()))
        assert parts == _verdicts(reverse)
        kept = _retained(prefix, withdrawn)
        assert kept == _retained(reverse, withdrawn)
        assert kept == {
            key
            for key in IDS
            if key not in withdrawn
            and combine(parts[key].values()) != "outside"
        }
        assert kept <= previous
        previous = kept


@settings(max_examples=12)
@given(choice=st.sampled_from(CHOICES))
def test_the_same_value_cannot_be_required_and_forbidden(choice):
    value = next(v for row in ROWS.values() for v in choice.values(row))
    with pytest.raises(ValueError, match="included and excluded"):
        validate_conditions({choice.name: formats([value], exclude=[value])})


def _search(conditions, withdrawn):
    request = RetrievalRequest(query=CATALOG_TOPIC, conditions=conditions)
    engine = RetrievalEngine(Backend(), SETTINGS)
    engine.facets.bundle = BUNDLE
    with patch(
        "depositarai.api.retrieval.candidates.withdrawals",
        return_value=SimpleNamespace(ids=withdrawn),
    ):
        return asyncio.run(engine.search(request, "a" * 32))


@pytest.mark.parametrize(
    ("field", "first", "second", "year"),
    [
        ("publisher", "測試氣候中心", "觀測研究室", "2024"),
        ("licence", "cc-by", "cc-by-nc-sa", "2024"),
        ("language", "中文", "英文", "2024"),
        ("data_type", "影像", "文件", "2024"),
        ("file_access", "none", "on_request", "2023"),
    ],
)
def test_can_add_another_value_with_the_year_still_set(
    field, first, second, year
):
    conditions = {
        "time": {"start": year, "end": year},
        field: formats([first]),
    }
    reply = _search(conditions, set())
    shown = {card["dataset_id"] for card in reply["cards"]}
    assert shown
    expanded = _search(conditions | {field: formats([first, second])}, set())
    assert shown < {card["dataset_id"] for card in expanded["cards"]}
    options = {o["value"] for o in reply["facets"][field]}
    options.update(reply.get("alternatives", {}).get(field, ()))
    assert second in options
    if field == "publisher":
        assert shown == set(IDS[:2])
        assert options == {first, second}


def test_withdrawal_before_rendering_removes_an_unseen_alternative():
    conditions = {
        "time": {"start": "2024", "end": "2024"},
        "publisher": formats(["測試氣候中心"]),
    }
    engine = RetrievalEngine(Backend(), SETTINGS)
    engine.facets.bundle = BUNDLE
    before = SimpleNamespace(ids=set())
    after = SimpleNamespace(ids={IDS[2]})
    with patch(
        "depositarai.api.retrieval.candidates.withdrawals",
        side_effect=[before, before, before, after],
    ):
        reply = asyncio.run(
            engine.search(
                RetrievalRequest(query=CATALOG_TOPIC, conditions=conditions),
                "a" * 32,
            )
        )
    assert len(reply["cards"]) == 2
    assert "publisher" not in reply.get("alternatives", {})


def test_formats_are_already_independent_of_card_facets():
    selected = {"formats": formats(["TIFF"])}
    reply = _search(selected, set())
    assert "formats" not in reply["facets"]
    assert "formats" not in reply.get("alternatives", {})
    expanded = _search({"formats": formats(["TIFF", "CSV"])}, set())
    assert {card["dataset_id"] for card in expanded["cards"]} == set(IDS[:4])


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("(10.5555/river)", [1, 2]),
        ("10.5555/river;", [1]),
        ("[10.5555/river].", [1]),
        ("「doi:10.5555/RIVER」，", [1]),
        ("（https://doi.org/10.5555/river）", [1, 2]),
        ("“10.5555/river(2)”.", [3]),
        ("(10.5555/river(2));", [3]),
        ("『１０．５５５５／ｒｉｖｅｒ（２）』", [3]),
        ("10.5555/river(2).", [3]),
        ("10.5555/river(2)；", [3]),
        ("【10.5555/river(2)】。", [3]),
        ("'10.5555/river(2)'", [3]),
        ("10.5555/river(2)extra", []),
        ("10.5555/river/extra", []),
        ("10.5555/river(2", []),
        ("(10.5555/shared);", []),
        ("10.5555/river(\n  2)", [3]),
        ("https://doi.org/10.5555/ri\r\nver(2)", [3]),
        ("10.5555/\nriver(2)", [3]),
        ("10.5555/ri\nver", [1]),
        ("10.\n5555/river(2)", [3]),
        ("10.5555\n/river(2)", [3]),
        ("10.5555/river(2)\n10.5555/river", [1, 3]),
        ("10.5555/river (2)", [1]),
        ("(10.5555/river), 10.5555/river(2)", [1, 2, 3]),
    ],
)
def test_citation_doi_boundaries(text, expected):
    rows = [result(i, 1.0) for i in range(1, 4)]
    ids = [row["dataset_id"] for row in rows]
    keys = public_key_index(
        rows,
        {
            ids[0]: (("10.5555/river", "doi"), ("10.5555/shared", "doi")),
            ids[1]: (("10.5555/river)", "doi"), ("10.5555/shared", "doi")),
            ids[2]: (("10.5555/river(2)", "doi"),),
        },
    )
    for message in (text, checked_message(text)):
        for withdrawn in ((), (ids[0],), (ids[1],)):
            matches = verified_public_keys(keys, message, withdrawn)
            assert {match.dataset_id for match in matches} == {
                ids[i - 1] for i in expected if ids[i - 1] not in withdrawn
            }


def test_reference_requires_unique_complete_catalog_metadata():
    rows = [
        result(i, 1.0) | {"title": "河川 2004", "organization_title": "研究室"}
        for i in (1, 2)
    ]
    first, second = [row["dataset_id"] for row in rows]
    display = {
        first: {"citation": {"author": "林小明"}},
        second: {"citation": {"author": "王小華"}},
    }
    index = public_key_index(rows, {}, display)
    citation = "林小明。〈河川 2004〉。研究室，2026。"
    for message in (citation, "河川 2004，林小明，研究室 (2026-05-20)"):
        assert [
            k.dataset_id for k in verified_public_keys(index, message, ())
        ] == [first]
        assert not verified_public_keys(index, message, (first,))
    for message in (
        "林小明。河川。研究室，2026。",
        "林小明。河川 2004。研究室，2026，CSV",
        "林小明。河川 2004。研究室，12026",
        "林小明。河川 2004。研究室，20260",
        "河川 2004，研究室，2026",
    ):
        assert not verified_public_keys(index, message, ())
    # A date inside a longer number must not leave a matching title.
    digits = {"Lee 1 Lab": (first, "citation")}
    for text in ("Lee 12026 Lab", "Lee 20261 Lab"):
        assert not verified_public_keys(digits, text, ())
    # Two possible dates leave two different complete citations.
    ambiguous = {
        "Lee River 2024 Lab": (first, "citation"),
        "Lee 2020 River Lab": (second, "citation"),
    }
    assert not verified_public_keys(ambiguous, "Lee 2020 River 2024 Lab", ())
    display[second] = display[first]
    shared = public_key_index(rows, {}, display)
    assert not verified_public_keys(shared, citation, (second,))


@settings(max_examples=24)
@given(
    conditions=_conditions(),
    withdrawn=st.sets(st.sampled_from(IDS)),
)
def test_cards_and_option_counts_follow_the_visible_rows(
    conditions, withdrawn
):
    reply = _search(conditions, withdrawn)
    assert reply["status"] == "ok"
    cards = reply["cards"]
    shown = {card["dataset_id"] for card in cards}
    assert len(shown) == len(cards)
    assert shown == _retained(conditions, withdrawn)
    parts = _verdicts(conditions)
    for card in cards:
        expected = parts[card["dataset_id"]]
        assert (
            card["organization_id"]
            == f"org-{IDS.index(card['dataset_id']) + 1}"
        )
        assert card["condition_parts"] == expected
        assert card["condition_status"] == (
            combine(expected.values()) if conditions else "not_checked"
        )
    for choice in CHOICES:
        options = reply["facets"][choice.name]
        counts = {o["value"]: o["count"] for o in options}
        selected = conditions.get(choice.name, formats())
        values = set(selected["include"] + selected["exclude"])
        for key in shown:
            values.update(choice.values(ROWS[key]))
        assert counts == {
            value: sum(value in choice.values(ROWS[key]) for key in shown)
            for value in values
        }


def _added_rows(rows, choice, included, value):
    """A row already admitted keeps its verdict when an OR grows."""
    found = {}
    for key, blocked, state in rows:
        if blocked is not None and blocked != choice.name:
            continue
        values = choice.values(ROWS[key])
        if set(values).intersection([*included, value]):
            found[key] = state
        elif not values and choice.unknown_if_missing:
            found[key] = "unknown"
    return found


@settings(max_examples=64)
@given(conditions=_conditions(), withdrawn=st.sets(st.sampled_from(IDS)))
@example(conditions={"data_type": formats(["影像"])}, withdrawn=set())
@example(
    conditions={"data_type": formats(["文件"], exclude=["影像"])},
    withdrawn={IDS[4]},
)
@example(conditions={"licence": formats(["open"])}, withdrawn={IDS[0]})
def test_each_offer_agrees_with_applying_the_edit_to_every_row(
    conditions, withdrawn
):
    eligible = set(IDS) - withdrawn
    rows = list(facet_rows(BUNDLE, eligible, conditions, None))
    reply = _search(conditions, withdrawn)
    for choice in CHOICES:
        field = choice.name
        group = conditions.get(field, formats())
        offered = {o["value"] for o in reply["facets"][field]} | set(
            reply.get("alternatives", {}).get(field, ())
        )
        assert set(group["exclude"]).isdisjoint(
            reply.get("alternatives", {}).get(field, ())
        )
        offered -= set(group["include"] + group["exclude"])
        possible = {v for key in eligible for v in choice.values(ROWS[key])}
        possible -= set(group["include"] + group["exclude"])
        for value in possible:
            edit = formats(
                [*group["include"], value], exclude=group["exclude"]
            )
            parts = _verdicts(conditions | {field: edit})
            slow = {
                key: combine(parts[key].values())
                for key in eligible
                if combine(parts[key].values()) != "outside"
            }
            assert (value in offered) == any(
                value in choice.values(ROWS[key]) for key in slow
            )
            if value in offered:
                fast = _added_rows(rows, choice, group["include"], value)
                assert fast.keys() == slow.keys()
                assert Counter(fast.values()) == Counter(slow.values())
                assert fast == slow


@settings(max_examples=20)
@given(withdrawn=st.sets(st.sampled_from(IDS)))
def test_withdrawn_identifiers_cannot_be_pinned_by_a_link(withdrawn):
    rows = [
        result(i, 1 / i) | {"dataset_id": key} for i, key in enumerate(IDS, 1)
    ]
    keys = public_key_index(rows, {})
    for row in rows:
        for value in (row["url"], row["dataset_id"]):
            matches = verified_public_keys(keys, f"水質 {value}.", withdrawn)
            key = row["dataset_id"]
            expected = [] if key in withdrawn else [key]
            assert [match.dataset_id for match in matches] == expected


@settings(max_examples=24)
@given(
    size=st.integers(2, 20),
    position=st.integers(1, 19),
    title=st.sampled_from(
        ["River water quality", "河川水質監測", "Station 2.5"]
    ),
)
def test_a_recalled_unique_title_beats_a_stronger_distractor(
    size, position, title
):
    rows = [result(i, 1 / i) for i in range(1, size + 1)]
    slot = min(position, size - 1)
    chosen = rows[slot] | {"title": title}
    rows[slot] = chosen
    key = chosen["dataset_id"]
    report = {
        "rerank_status": "applied",
        "_relevant": {rows[0]["dataset_id"]},
        "_scores": {r["dataset_id"]: 6.0 - i for i, r in enumerate(rows)},
    }
    pin_first(RetrievalRequest(query=title), report, rows, title, ())
    assert ordered_rows(rows, report)[0]["dataset_id"] == key


def test_copies_keep_their_place_group_and_verified_period():
    conditions = {
        "place": "county:63000",
        "time": {"start": "2021", "end": "2022"},
        "formats": formats(["CSV"]),
    }
    backend = RetrievalFixture()
    backend.retrieval = report("rain", 3, conditions=conditions)
    for row in backend.retrieval["results"][:2]:
        row["presentation"] = {"duplicate_key": "a" * 64}
    keys = [row["dataset_id"] for row in backend.retrieval["results"]]
    backend.states = dict.fromkeys(keys, "unknown")
    backend.parts = {
        key: {"place": place, "time": "match", "formats": "unknown"}
        for key, place in zip(
            keys, ("match", "unknown", "unknown"), strict=True
        )
    }
    engine = RetrievalEngine(backend, SETTINGS)
    request = RetrievalRequest(query="rain", conditions=conditions)
    cards = asyncio.run(engine.search(request, "test"))["cards"]
    assert [c["dataset_id"] for c in cards] == keys
    assert cards[0]["time_relation"] == "covers"
