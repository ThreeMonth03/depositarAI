"""Try the check of a Pod's limits with a stand-in for the cluster."""

import re
import socket
from pathlib import Path

import pytest

from tests.deployment.guide_examples import run

STUBS = Path(__file__).parent / "fixtures/test_pod_stubs.sh"
CHECK = Path("scripts/operations/check-pod-limits.sh")


def try_limit(name, address="127.0.0.1/1", **env):
    host, port = address.split("/")
    script = CHECK.read_text().replace("/var/log/pods", env.get("logs", ""))
    script = script.replace('("1.1.1.1", 443)', f'("{host}", {port})')
    script = f"set -- {name}\n{STUBS.read_text()}\n{script}"
    return run(script, SITE_NAMESPACE="library", **env)


@pytest.mark.parametrize(("kept", "limited"), [(2, True), (4, False)])
def test_a_pod_shows_how_many_log_files_stay(tmp_path, kept, limited):
    """A Pod writes six times, and Kubernetes keeps some full files."""
    (tmp_path / "library_web_1").mkdir()
    (tmp_path / "library_web_1/0.log").touch()
    result = try_limit("logs", logs=str(tmp_path), kept=str(kept))
    assert "60000006 " in result.stdout
    assert ("Limited: " in result.stdout) == limited
    assert (result.returncode == 0) == limited
    assert "deleted library limit-test-" in result.stdout


@pytest.mark.parametrize(
    ("open_in", "said"),
    [
        ("default", "Closed: "),
        ("default library", "Open: "),
        ("", "Not checked: "),
    ],
)
def test_a_pod_shows_whether_the_site_can_reach_the_internet(open_in, said):
    with socket.create_server(("127.0.0.1", 0)) as server:
        address = f"127.0.0.1/{server.getsockname()[1]}"
        result = try_limit("internet", address, open_in=open_in)
    assert said in result.stdout + result.stderr
    assert (result.returncode == 0) == (said == "Closed: ")


@pytest.mark.parametrize(
    ("name", "fails"),
    [
        ("logs", "run"),
        ("logs", "wait"),
        ("internet", "run"),
        ("internet", "wait"),
        ("internet", "logs"),
    ],
)
def test_a_pod_that_fails_shows_nothing(tmp_path, name, fails):
    result = try_limit(name, logs=str(tmp_path), kept="2", fails=fails)
    assert result.returncode
    assert not re.search("Limited|Closed", result.stdout)
