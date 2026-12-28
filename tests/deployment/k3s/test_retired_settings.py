import pytest

from depositarai.operations.deployment.release.retired_settings import migrate


@pytest.mark.parametrize(
    ("old", "new", "value"),
    [
        ("storage.quota", "storage.visitorCounters", "768Mi"),
        ("monitoring", "monitoringKeepsLogs", False),
        ("inputs.eligibility", "inputs.withdrawals", "eligibility"),
        ("eligibility.metricsNamespace", "monitoring.namespace", "obs"),
        ("eligibility.metricsRelease", "monitoring.release", "obs"),
        ("withdrawals.metricsNamespace", "monitoring.namespace", "obs"),
        ("withdrawals.metricsRelease", "monitoring.release", "obs"),
        ("sourceLogExpiryReady", "logCleanupConfirmed", True),
        ("cutover.publicOrigin", "entry.origin", "https://example.org"),
        ("cutover.nodeName", "placement.nodeName", "node"),
        ("cutover.refreshSlot", "refresh.slot", "seed"),
        ("cutover.office.precheck", "entry.proxy.precheck", True),
        ("cutover.office.enabled", "entry.proxy.enabled", False),
        ("cutover.office.bindAddress", "entry.proxy.bindAddress", "192.0.2.1"),
        ("cutover.office.bindPort", "entry.proxy.bindPort", 9443),
        (
            "cutover.office.vmCIDR",
            "entry.proxy.frontMachineCIDR",
            "192.0.2.2/32",
        ),
        (
            "cutover.office.clientFingerprints",
            "entry.proxy.clientFingerprints",
            ["a" * 64],
        ),
        ("cutover.office.settings", "entry.proxy.settings", "settings"),
        ("cutover.office.tls", "entry.proxy.tls", "tls"),
        ("entryPolicy.session_limit", "entryPolicy.session_per_guest", 7),
        (
            "entryPolicy.quota_individual_window_seconds",
            "entryPolicy.quota_guest_window_seconds",
            7200,
        ),
        (
            "entryPolicy.tightened_quotas.session_limit",
            "entryPolicy.tightened_quotas.session_per_guest",
            4,
        ),
    ],
)
def test_each_old_name_moves_its_value_and_names_a_conflict(old, new, value):
    def setting(path, value, base=None):
        root = {} if base is None else base
        target = root
        *parts, name = path.split(".")
        for part in parts:
            target = target.setdefault(part, {})
        target[name] = value
        return root

    given = setting(old, value)
    expected = setting(new, value)
    assert migrate(given) == expected
    assert given == setting(old, value)
    installed = setting(new, "previous")
    combined = setting(old, value, setting(new, "previous"))
    assert migrate(combined, installed) == expected
    with pytest.raises(ValueError) as error:
        migrate(combined)
    assert str(error.value) == f"{old} and {new} disagree"


def test_listener_keeps_the_pin_and_the_address_of_the_machine_in_front():
    old = {
        "images": {"office-origin": "pin"},
        "restartNonce": {"office-origin": "1"},
        "entry": {"proxy": {"vmCIDR": "192.0.2.7/32"}},
    }
    assert migrate(old) == {
        "images": {"frontMachineListener": "pin"},
        "restartNonce": {"frontMachineListener": "1"},
        "entry": {"proxy": {"frontMachineCIDR": "192.0.2.7/32"}},
    }


def test_monitoring_was_a_switch_and_names_a_place_now():
    place = {"namespace": "obs", "release": "metrics"}
    assert migrate({"monitoring": place}) == {"monitoring": place}
    assert migrate({"monitoring": None}) == {"monitoring": None}
    given = {
        "monitoring": False,
        "withdrawals": {"metricsNamespace": "other"},
    }
    installed = {"monitoring": place}
    assert migrate(given, installed) == {
        "monitoring": place | {"namespace": "other"},
        "monitoringKeepsLogs": False,
    }
    assert installed == {"monitoring": place}
    with pytest.raises(ValueError, match="unknown setting below withdrawals"):
        migrate({"withdrawals": {"metricsName": "obs"}})


def test_partial_proxy_and_equal_values():
    old = {"enabled": False, "bindAddress": "192.0.2.7"}
    new = {"enabled": False, "bindPort": 9443}
    flags = {"enabled": True, "gpuEnabled": True, "redisEnabled": True}
    given = {"cutover": {"office": old, **flags}, "entry": {"proxy": new}}
    assert migrate(given) == {"entry": {"proxy": old | new}}
    assert given["cutover"] == {"office": old, **flags}


@pytest.mark.parametrize("key", ["enabled", "gpuEnabled", "redisEnabled"])
@pytest.mark.parametrize("value", [True, False, 1, "true", None])
def test_retired_flags_require_true(key, value):
    if value is True:
        assert migrate({"cutover": {key: value}}) == {}
        return
    given = {"cutover": {key: value}}
    with pytest.raises(ValueError, match=rf"cutover\.{key}.*delete it"):
        migrate(given)
    del given["cutover"][key]
    assert migrate(given) == {}


@pytest.mark.parametrize("old", [{"extra": 1}, {"office": {"extra": 1}}])
def test_unknown_keys(old):
    with pytest.raises(ValueError, match="unknown setting below cutover"):
        migrate({"cutover": old})


def test_equal_values_of_different_types_disagree():
    with pytest.raises(ValueError, match="disagree"):
        migrate({"monitoring": True, "monitoringKeepsLogs": 1})


def test_shared_search_options_keep_the_other_installed_fields():
    installed = {"sharedSearches": {"enabled": True, "directory": "records"}}
    given = installed | {"trace": {"expiryReady": True, "enabled": False}}
    assert migrate(given, installed) == {
        "sharedSearches": {
            "enabled": False,
            "directory": "records",
            "deletionTimerVerified": True,
        }
    }
    with pytest.raises(ValueError, match="trace.enabled and sharedSearches"):
        migrate(given)
