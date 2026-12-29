"""A wrong setting of the public entry stops the release and is named."""

import json
import runpy

import pytest

from depositarai.operations.deployment.release import (
    commands as release_commands,
)
from depositarai.operations.deployment.release import settings

from .site_values import VALUES


@pytest.mark.parametrize(
    ("policy", "message"),
    [
        (
            {"quota_window_seconds": "7" * 8},
            "limits_invalid: quota_window_seconds: expected a whole number "
            "from 60 to 604800, found text",
        ),
        (
            {"quota_global": 0},
            "limits_invalid: quota_global: expected a whole number from 1 to "
            "100000, found 0",
        ),
        (
            {"quota_per_guest": 500},
            "network_limits_invalid: quota_per_guest: 500 in 3600 s doesn't "
            "fit into quota_per_network, 60 in 3600 s",
        ),
        (
            {"quota_global": 5},
            "network_limits_invalid: quota_per_network: 60 in 3600 s doesn't "
            "fit into a quarter of quota_global, 5 in 3600 s",
        ),
        (
            {"session_per_network": 9},
            "session_limits_invalid: session_per_guest: 10 in 3600 s doesn't "
            "fit into session_per_network, 9 in 3600 s",
        ),
        (
            {"abuse_allowlist": ["192.0.2.0/24", "198.51.100.7/24"]},
            "abuse_allowlist: abuse_allowlist, entry 2: expected the first "
            "address and the prefix of a new network, at least /24 (IPv6 /64)",
        ),
    ],
)
def test_the_program_prints_which_value_is_wrong(
    site, folder, monkeypatch, policy, message
):
    printed = failure(folder, monkeypatch, VALUES | {"entryPolicy": policy})
    assert printed == f"k3s_settings_failed (public_entry_{message})"


def failure(folder, monkeypatch, values):
    """Run the program with these values, and return its last line."""
    fake = release_commands._run

    def run(tool, *arguments, **options):
        if tool == "helm":
            return json.dumps(values).encode()
        return fake(tool, *arguments, **options)

    monkeypatch.setattr(release_commands, "_run", run)
    monkeypatch.setattr("sys.argv", ["k3s-settings", "site", str(folder)])
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(settings.__file__, run_name="__main__")
    return str(stopped.value)


ORIGIN = "entry.origin: expected https:// and the name of the site"
SOURCE_CIDR = (
    "entry.proxy.frontMachineCIDR: expected one IPv4 address with /32"
)
FINGERPRINTS = "entry.proxy.clientFingerprints: expected a list of one or"


@pytest.mark.parametrize(
    ("origin", "proxy", "message"),
    [
        ("https://office.example.test/", {}, ORIGIN),
        ("https://Office.example.test", {}, ORIGIN),
        ("http://office.example.test", {}, ORIGIN),
        (
            "https://office.example.test",
            {"frontMachineCIDR": "192.0.2.0/24"},
            SOURCE_CIDR,
        ),
        (
            "https://office.example.test",
            {"frontMachineCIDR": "192.0.2.7"},
            SOURCE_CIDR,
        ),
        (
            "https://office.example.test",
            {"frontMachineCIDR": "vm.example.test/32"},
            SOURCE_CIDR,
        ),
        *(
            (
                "https://office.example.test",
                {"clientFingerprints": value},
                FINGERPRINTS,
            )
            # openssl -fingerprint prints the first form.
            for value in ([":".join(["AB"] * 32)], "a" * 64, ["a" * 64] * 2)
        ),
        (
            "",
            {"frontMachineCIDR": ""},
            "set entry.origin, entry.proxy.frontMachineCIDR",
        ),
    ],
)
def test_a_typing_error_in_the_listener_is_named(
    site, folder, monkeypatch, origin, proxy, message
):
    proxy = VALUES["entry"]["proxy"] | proxy
    entry = {"origin": origin, "proxy": proxy}
    printed = failure(folder, monkeypatch, VALUES | {"entry": entry})
    assert printed.startswith(f"k3s_settings_failed ({message}")


@pytest.mark.parametrize(
    ("policy", "message"),
    [
        ({"quota_per_visitor": 1}, "public_entry_fields"),
        ({"quota_per_guest": 500}, "public_entry_network_limits_invalid"),
        ({"abuse_allowlist": ["0.0.0.0/0"]}, "public_entry_abuse_allowlist"),
    ],
)
def test_a_wrong_policy_stops_the_release(site, capsys, policy, message):
    with pytest.raises(ValueError, match=message):
        site[0](capsys, entryPolicy=policy)


def test_listener_reports_all_bad_fields_before_reading_secrets(
    site, folder, monkeypatch
):
    proxy = VALUES["entry"]["proxy"] | {
        "frontMachineCIDR": "private",
        "clientFingerprints": ["private"],
    }
    values = VALUES | {"entry": {"origin": "private", "proxy": proxy}}
    message = failure(folder, monkeypatch, values)
    assert all(
        field in message for field in (ORIGIN, SOURCE_CIDR, FINGERPRINTS)
    )
    assert "private" not in message
    assert not site[1]


def test_a_missing_value_stops_the_release_and_is_named(site, capsys):
    proxy = VALUES["entry"]["proxy"] | {"clientFingerprints": []}
    with pytest.raises(ValueError, match="clientFingerprints"):
        site[0](capsys, entry=VALUES["entry"] | {"proxy": proxy})
    for output, message in (
        (r"jsonpath={.data.public-edge\.pem}", "entry-tls has no public-edge"),
        ("jsonpath={.spec.clusterIP}", "kube-dns has no IPv4 address"),
    ):
        with pytest.raises(ValueError, match=message):
            site[0](capsys, missing=output)
