"""Settings of a site that is open to visitors."""

import pytest
import yaml

from depositarai.operations.shared import kubernetes_yaml
from tests.support.handbook import commands_under

from .stand_in_machine import (
    installed,
    invoke,
    pods,
    render,
    visitor_settings,
)


@pytest.mark.parametrize(
    "step", ["Turn on the entry", "Let a few visitors in"]
)
def test_visitors_need_only_the_settings_of_their_page(
    machine, refresh_config, tmp_path, step
):
    file = refresh_config
    values = visitor_settings(file, step)
    listener_settings = values["entry"]["proxy"]
    file.write_text(yaml.safe_dump(values))
    status, out, err = invoke(file, "--check")
    assert (status, err) == (0, "")
    assert ("Visitors can open it" in out) == (step == "Let a few visitors in")
    assert ("port-forward" in out) == (step == "Turn on the entry")
    installed(file)
    # The release writes these two for the check and for visitors.
    _, made, _ = machine.releases[-1]
    made["inputs"]["entrySettings"] = listener_settings["settings"] = (
        "settings"
    )
    file.write_text(yaml.safe_dump(values))
    text = render(tmp_path, made, file)
    assert {"public-edge", "quota-redis", "office-origin"} <= set(pods(text))
    [web] = pods(text)["web"]["containers"]
    origin = "https://search.example.org"
    assert {"name": "WEB_PUBLIC_ORIGIN", "value": origin} in web["env"]
    # Until visitors may come in, no port of the machine is open.
    assert ("hostPort" in text) == (step == "Let a few visitors in")


@pytest.mark.parametrize("flags", [(), ("--check",)])
@pytest.mark.parametrize("refresh", [None, {"enabled": False}])
def test_public_install_requires_withdrawals(machine, file, flags, refresh):
    values = visitor_settings(file, "Let a few visitors in")
    values.pop("refresh")
    if refresh:
        values["refresh"] = refresh
    file.write_text(yaml.safe_dump(values))
    code, _, err = invoke(file, *flags)
    assert code == 1 and "refresh.enabled" in err
    assert "refresh.withdrawals" in err
    assert not machine.changes and not machine.releases

    values["refresh"] = {"enabled": False, "withdrawals": "manual"}
    file.write_text(yaml.safe_dump(values))
    code, out, err = invoke(file, *flags)
    assert (code, err) == (0, "")
    assert not machine.timers
    if flags:
        assert "by hand" in out


@pytest.mark.parametrize("policy", [None, {}, {"observability_access": False}])
def test_listener_uses_default_limits(machine, file, policy):
    values = visitor_settings(file, "Turn on the entry")
    if policy is None:
        del values["entryPolicy"]
    else:
        values["entryPolicy"] = policy
    file.write_text(yaml.safe_dump(values))
    code, out, err = invoke(file, "--check")
    assert (code, err) == (0, "")
    assert "20 / 3600 s, 60 / 3600 s, 300 / 3600 s" in out
    assert "10 / 3600 s, 40 / 3600 s, 1000 / 3600 s" in out
    installed(file)


def test_preview_says_why_a_limit_does_not_fit(machine, file):
    values = visitor_settings(file, "Turn on the entry")
    values["entryPolicy"] = {"quota_per_guest": 80}
    file.write_text(yaml.safe_dump(values))
    code, _, err = invoke(file, "--check")
    assert code == 1
    assert "quota_per_guest: 80 in 3600 s doesn't fit into" in err
    assert "quota_per_network, 60 in 3600 s" in err


def test_a_private_site_hears_that_its_limits_do_nothing(machine, file):
    values = yaml.safe_load(file.read_text())
    values["entryPolicy"] = {"quota_per_guest": 40}
    file.write_text(yaml.safe_dump(values))
    code, out, err = invoke(file, "--check")
    assert (code, err) == (0, "")
    assert "the limits in entryPolicy have no effect" in out


@pytest.mark.parametrize("flags", [(), ("--check",)])
def test_a_private_site_names_the_switch_for_logging_addresses(
    machine, file, flags
):
    with file.open("a") as settings:
        settings.write("entryPolicy: {observability_access: 'false'}\n")
    code, _, err = invoke(file, *flags)
    assert code == 1 and not machine.changes
    assert "entryPolicy.observability_access: use true or false" in err


@pytest.mark.parametrize("flags", [(), ("--check",)])
def test_install_needs_a_listener_for_public_entry(machine, file, flags):
    values = visitor_settings(file, "Turn on the entry")
    del values["entry"]["proxy"], values["images"]
    file.write_text(yaml.safe_dump(values))
    code, _, err = invoke(file, *flags)
    assert code == 1 and "entry.proxy" in err
    assert "For a private site, set publicEntry.enabled to false." in err
    assert not machine.changes


def test_monitoring_guide_opens_metrics_to_one_release(
    machine, file, tmp_path
):
    installed(file)
    setting = commands_under(
        "monitoring.md", "1. Let it read the numbers", "yaml"
    )
    file.write_text(file.read_text() + "\n" + setting)
    installed(file)
    text = render(tmp_path, machine.values, file)
    (policy,) = (
        item
        for item in kubernetes_yaml.objects(text)
        if item["metadata"]["name"] == "conversation-api-metrics"
    )
    (rule,) = policy["spec"]["ingress"]
    (source,) = rule["from"]
    assert source["namespaceSelector"]["matchLabels"] == {
        "kubernetes.io/metadata.name": "metrics"
    }
    assert source["podSelector"]["matchLabels"] == {
        "app.kubernetes.io/name": "depositarai-observability",
        "app.kubernetes.io/instance": "metrics",
        "app.kubernetes.io/component": "metrics",
    }
    assert rule["ports"] == [{"port": 8000, "protocol": "TCP"}]
    assert not machine.timers
