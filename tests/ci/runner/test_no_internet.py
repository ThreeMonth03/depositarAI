"""Check that a test can't reach the internet, but still its own machine."""

import os
import socket
import subprocess
import sys
from urllib.request import getproxies

import pytest

# Even without the block, these lead nowhere: no name may end in .invalid, and
# RFC 7526 retired the address.
SITE = "site.invalid"
ADDRESS = "192.88.99.1"


def refusal(host):
    return pytest.raises(RuntimeError, match=f"tried to reach {host}\\. ")


@pytest.mark.parametrize("host", [SITE, ADDRESS, f"::ffff:{ADDRESS}"])
def test_a_lookup_names_the_public_host(host):
    with refusal(host):
        socket.create_connection((host, 443), timeout=1)


@pytest.mark.parametrize(
    ("kind", "call"),
    [
        (socket.SOCK_STREAM, lambda client, to: client.connect(to)),
        (socket.SOCK_STREAM, lambda client, to: client.connect_ex(to)),
        (socket.SOCK_DGRAM, lambda client, to: client.sendto(b"", to)),
        (
            socket.SOCK_DGRAM,
            lambda client, to: client.sendmsg([b""], [], 0, to),
        ),
    ],
    ids=["connect", "connect_ex", "sendto", "sendmsg"],
)
def test_a_connection_names_the_public_address(kind, call):
    with socket.socket(type=kind) as client, refusal(ADDRESS):
        call(client, (ADDRESS, 443))


@pytest.mark.parametrize(
    "host", ["localhost", "127.0.0.1", "::1", "fd00::1", "198.18.0.2"]
)
def test_this_machine_and_private_networks_stay_open(host):
    # An address needs no name server, so this sends nothing.
    assert socket.getaddrinfo(host, 443)


def test_unix_sockets_stay_open():
    with (
        socket.socket(socket.AF_UNIX) as client,
        pytest.raises(FileNotFoundError),
    ):
        client.connect("/no/such/socket")


def test_no_proxy_is_left():
    assert getproxies().keys() <= {"no"}


@pytest.mark.parametrize("proxy", ["http_proxy", "https_proxy", "all_proxy"])
@pytest.mark.parametrize("spelling", [str.lower, str.upper])
def test_conftest_alone_is_enough(proxy, spelling):
    environment = {**os.environ, spelling(proxy): "http://127.0.0.1:1"}
    # The run around this test has put the block there.
    del environment["PYTHONPATH"]
    tests = (test_a_lookup_names_the_public_host, test_no_proxy_is_left)
    result = subprocess.run(
        [
            *(sys.executable, "-B", "-m", "pytest", "-q"),
            *(f"{__file__}::{test.__name__}" for test in tests),
        ],
        env=environment,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == pytest.ExitCode.OK, result.stdout


def test_a_program_that_a_test_starts_has_the_same_block():
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            f"import socket; socket.create_connection(({SITE!r}, 443))",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 1
    assert f"A test tried to reach {SITE}. " in result.stderr
