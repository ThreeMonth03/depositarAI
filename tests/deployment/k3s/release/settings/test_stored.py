"""The files for nginx and Redis that a release stores, and their names."""

import json

import pytest

from depositarai.operations.deployment.release import settings
from tests.support.png import make_png

from .site_values import VALUES


def test_a_release_checks_the_switch_before_visitors_arrive(site, capsys):
    render, _ = site
    with pytest.raises(ValueError, match="inputs.entryMode"):
        render(capsys, inputs=VALUES["inputs"] | {"entryMode": "missing"})
    _, _, output = render(capsys)
    assert "entryPolicy.tightened_quotas" in output


def test_empty_policy_renders_the_same_limits_as_defaults(site, capsys):
    from depositarai.operations.deployment.public_entry.policy import (
        QUOTA_DEFAULTS,
    )

    render_settings = site[0]
    empty = render_settings(capsys, entryPolicy={})[1]
    explicit = render_settings(capsys, entryPolicy=QUOTA_DEFAULTS)[1]
    assert empty == explicit


def test_release_names_only_changed_catalog_keys(folder, capsys):
    old = {
        "address": "https://example.org",
        "name": {"zh": "館藏", "en": "Library"},
        "filter": "",
        "fields": {},
        "types": [],
    }
    installed = folder / "values.json"
    installed.write_text(json.dumps({"sourceRevision": "a", "site": old}))
    values = folder / "site.yaml"
    new = {**old, "country": "Canada", "timezone": "America/Toronto"}
    options = ("-f", str(installed), "-f", str(values))
    values.write_text(json.dumps({"site": new}))
    assert settings._release_values("site", folder, options)["site"] == new
    shown = capsys.readouterr().out
    assert shown.split()[-2:] == ["site.country", "site.timezone"]
    new["name"] = {"zh": "公開資料", "en": "Public Data"}
    values.write_text(json.dumps({"site": new}))
    with pytest.raises(ValueError, match="^Only install changes site.name"):
        settings._release_values("site", folder, options)
    new.update(
        address="https://other.example.org",
        filter="organization:parks",
        types=["info"],
        fields={"title": "extras.title"},
    )
    values.write_text(json.dumps({"site": new}))
    with pytest.raises(ValueError) as error:
        settings._release_values("site", folder, options)
    assert str(error.value).startswith(
        "site changed: address, filter, types, fields."
    )
    assert "other.example.org" not in str(error.value)


def test_a_release_names_the_settings_after_their_content(site, capsys):
    render, reads = site
    items, values, _ = render(capsys)
    entry = values["inputs"]["entrySettings"]
    listener_settings = values["entry"]["proxy"]["settings"]
    assert values["countryCollector"] == {"entrySettings": entry}
    assert {*values["inputs"].values(), listener_settings} == set(items)
    assert all(item["immutable"] for item in items.values())
    nginx = items[entry]["data"]["antibot-nginx.conf"]
    assert "metrics-obs-country.monitoring.svc" in nginx
    assert "set_real_ip_from 198.51.100.0/24;" in nginx
    assert "192.0.2.7/32" in items[listener_settings]["data"]["nginx.conf"]
    assert render(capsys)[1] == values
    # A new quota changes only the settings of the public entry.
    changed = render(capsys, entryPolicy={"quota_per_guest": 40})[1]
    assert changed["inputs"].pop("entrySettings") != entry
    values["inputs"].pop("entrySettings")
    del changed["countryCollector"], values["countryCollector"]
    assert changed == values
    # No private key leaves the cluster.
    assert not any(".key" in read[-1] for read in reads)
    assert ("secret", "entry-tls", "json") not in reads


@pytest.mark.parametrize("name", ["a" * 44, "a" * 42 + "-b"])
def test_country_collector_uses_the_chart_service_name(site, capsys, name):
    country = {"release": name, "namespace": "monitoring"}
    items, values, _ = site[0](capsys, countryCollector=country)
    entry = values["inputs"]["entrySettings"]
    nginx = items[entry]["data"]["antibot-nginx.conf"]
    service = name[:43].removesuffix("-") + "-obs-country"
    assert f"{service}.monitoring.svc" in nginx
    assert f"{name}-obs-country.monitoring.svc" not in nginx


def test_a_site_without_visitors_gets_the_inner_settings(site, capsys):
    render, _ = site
    named = render(capsys)[1]["inputs"]
    inputs = {"entryTLS": "entry-tls"}
    items, values, shown = render(capsys, inputs=inputs, entry={})
    # They are the same as those of a site with a machine in front.
    del named["entrySettings"]
    assert values == {"inputs": named}
    assert set(named.values()) == set(items)
    assert "+ gateway-settings, which is new\n" in shown


def test_the_check_without_visitors_needs_the_whole_entry(site, capsys):
    open_to_all = site[0](capsys)
    proxy = VALUES["entry"]["proxy"] | {"enabled": False, "precheck": True}
    entry = VALUES["entry"] | {"proxy": proxy}
    assert site[0](capsys, entry=entry)[:2] == open_to_all[:2]


def test_a_private_release_replaces_its_own_old_gateway(site, capsys):
    inputs = {"entryTLS": "entry-tls"}
    old = site[0](capsys, inputs=inputs, entry={})[1]["inputs"]
    items, values, _ = site[0](
        capsys, inputs=inputs | old, entry={}, page={"title": "Library"}
    )
    changed = old | values["inputs"]
    assert changed["gatewaySettings"] != old["gatewaySettings"]
    assert changed["sessionsSettings"] == old["sessionsSettings"]
    gateway = items[changed["gatewaySettings"]]["data"]
    assert "Library" in gateway["page-settings.conf"]


def test_private_upgrade_refreshes_the_session_store_with_the_logo(
    site, folder, capsys
):
    render, _ = site
    inputs = {"entryTLS": "entry-tls"}
    items, values, _ = render(capsys, inputs=inputs, entry={})
    installed = values["inputs"]
    sessions = items[installed["sessionsSettings"]]["data"]
    assert " +zcount +zscore" in sessions["start.sh"]
    old = {
        **sessions,
        "start.sh": sessions["start.sh"].replace(" +zcount +zscore", ""),
    }
    previous = settings.stored("sessions-settings", old)
    installed["sessionsSettings"] = previous["metadata"]["name"]
    logo = folder / "mark.png"
    logo.write_bytes(make_png(192, bytes(193 * 192)))
    items, values, _ = render(
        capsys,
        inputs=inputs | installed,
        entry={},
        page={"logo": str(logo)},
    )
    names = values["inputs"]
    assert items[names["sessionsSettings"]]["data"] == sessions
    assert "logo.png" in items[names["gatewaySettings"]]["binaryData"]


@pytest.mark.parametrize("name", ["own", "sessions-settings-custom"])
def test_private_release_keeps_an_operator_session_store(site, capsys, name):
    inputs = {"entryTLS": "entry-tls", "sessionsSettings": name}
    items, values, _ = site[0](capsys, inputs=inputs, entry={})
    assert set(values["inputs"]) == {"gatewaySettings"}
    assert set(items) == {values["inputs"]["gatewaySettings"]}


def test_an_own_gateway_does_not_keep_our_old_session_store(site, capsys):
    inputs = {
        "entryTLS": "entry-tls",
        "gatewaySettings": "gateway-settings-custom",
        "sessionsSettings": f"sessions-settings-{'0' * 16}",
    }
    items, values, _ = site[0](capsys, inputs=inputs, entry={})
    assert set(values["inputs"]) == {"sessionsSettings"}
    sessions = items[values["inputs"]["sessionsSettings"]]["data"]
    assert " +zcount +zscore" in sessions["start.sh"]


def test_named_settings_of_a_site_without_visitors_stay(site, capsys):
    inputs = {"entryTLS": "entry-tls", "gatewaySettings": "own"}
    items, values, _ = site[0](capsys, inputs=inputs, entry={})
    assert (items, values) == ({}, {})
