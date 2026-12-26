"""Exercise a browser edit and a saved search across the Redis wire."""

from hypothesis import given, settings
from hypothesis import strategies as st

from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.retrieval.schemas import RetrievalText
from depositarai.website_backend.public_models import (
    PublicConditionEditor,
    PublicSavedSearch,
)
from depositarai.website_backend.redis_sessions import _decode
from depositarai.website_backend.session_status import _condition_editor
from depositarai.website_backend.sessions import (
    Session,
    Sessions,
    encode_session,
)
from depositarai.website_backend.user_turn import upstream_turn, user_turn
from tests.support.web_fixture import CATALOG_ROWS


def _edit(session, store, edit):
    payload = user_turn({"version": session.version, "edit": edit})
    request = upstream_turn(payload, session, store, None)
    session.state = request.plan().apply(session.state)
    session.version += 1
    return request


@settings(max_examples=28)
@given(
    topic=st.sampled_from(["河川水質", "Taipei rainfall", "臺灣 ERA5"]),
    row=st.sampled_from(CATALOG_ROWS),
    files=st.permutations(["PDF", "TIFF", "CSV"]),
    mode=st.sampled_from(["any", "all"]),
    group=st.sampled_from(
        ["formats_include", "formats_exclude", "language_include"]
    ),
)
def test_chips_and_restored_search_preserve_conditions(
    topic, row, files, mode, group
):
    publisher, types, languages, _, year = row
    state = SearchState.model_validate(
        {
            "topic": topic,
            "time": {"start": year, "end": year},
            "place": "county:63000",
            "publisher": {"include": [publisher]},
            "data_type": {"include": types},
            "language": {"include": languages},
            "formats": {
                "mode": mode,
                "include": files[:2],
                "exclude": files[2:],
            },
            "extensions": {"include": ["csv.gz"]},
        }
    )
    text = RetrievalText(query=topic, query_en=["water quality"])
    session = Session(0, state=state, version=1, retrieval_text=text)
    session.remember_search()
    session = _decode(encode_session(session, shared=True))
    saved = PublicSavedSearch.model_validate(session.history[0].model_dump())
    visible = saved.model_dump(mode="json")
    visible_state = visible["state"]
    assert SearchState.model_validate(visible_state) == state
    store = Sessions()
    editor = PublicConditionEditor.model_validate(
        _condition_editor(session, store)
    )
    ids = editor.model_dump(mode="json")["ids"]
    _edit(session, store, {"op": "remove", "id": ids[group]})
    assert group not in store.condition_ids(session)
    field, side = group.rsplit("_", 1)
    value = {"group": group, "values": visible_state[field][side]}
    if group == "formats_include":
        value["mode"] = mode
    _edit(session, store, {"op": "add", "value": value})
    assert session.state == state

    session.state = SearchState(topic="soil")
    restored = _edit(
        session, store, {"op": "restore", "version": visible["version"]}
    )
    assert session.state == state
    assert restored.retrieval_text == text
