import pytest

from depositarai.operations.deployment.release.retired_settings import migrate


def test_partial_proxy_and_equal_values():
    old = {"enabled": False, "bindAddress": "192.0.2.7"}
    new = {"enabled": False, "bindPort": 9443}
    flags = {"enabled": True, "gpuEnabled": True, "redisEnabled": True}
    given = {"cutover": {"office": old, **flags}, "entry": {"proxy": new}}
    assert migrate(given) == {"entry": {"proxy": old | new}}
    assert given["cutover"] == {"office": old, **flags}


@pytest.mark.parametrize("key", ["enabled", "gpuEnabled", "redisEnabled"])
@pytest.mark.parametrize("value", [False, 1, "true", None])
def test_retired_flags_require_true(key, value):
    with pytest.raises(ValueError, match=rf"cutover\.{key} must be true"):
        migrate({"cutover": {key: value}})


@pytest.mark.parametrize("old", [{"extra": 1}, {"office": {"extra": 1}}])
def test_unknown_keys(old):
    with pytest.raises(ValueError, match="unknown setting below cutover"):
        migrate({"cutover": old})


def test_conflict_names_both_paths_without_values():
    given = {"cutover": {"nodeName": "one"}, "placement": {"nodeName": "two"}}
    with pytest.raises(ValueError) as error:
        migrate(given)
    assert str(error.value) == (
        "cutover.nodeName and placement.nodeName disagree"
    )
    with pytest.raises(ValueError, match="disagree"):
        migrate({"monitoring": True, "monitoringKeepsLogs": 1})
