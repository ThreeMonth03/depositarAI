"""The test client names what a restricted shell denies it."""

import socket
import threading
from unittest.mock import MagicMock, Mock

import pytest

from tests.support.asgi_client import ASGITestClient


@pytest.mark.parametrize(
    ("owner", "method", "error", "missing"),
    [
        (threading.Thread, "start", PermissionError, "threads"),
        (threading.Thread, "start", RuntimeError, "threads"),
        (socket, "socketpair", PermissionError, "socket pair"),
    ],
)
def test_client_reports_what_the_shell_denies(
    monkeypatch, owner, method, error, missing
):
    def denied(*args, **kwargs):
        raise error

    monkeypatch.setattr(owner, method, denied)
    with pytest.raises(RuntimeError, match=missing) as failure:
        ASGITestClient(None)
    assert isinstance(failure.value.__cause__, error)


def test_client_reports_a_denied_wakeup_and_releases_the_pair(monkeypatch):
    worker = Mock()
    monkeypatch.setattr(threading, "Thread", lambda: worker)
    reader, writer = MagicMock(), MagicMock()
    monkeypatch.setattr(socket, "socketpair", lambda: (reader, writer))
    denied = BlockingIOError()
    writer.send.side_effect = denied
    with pytest.raises(RuntimeError, match="socket pair") as failure:
        ASGITestClient(None)
    assert failure.value.__cause__ is denied
    worker.join.assert_called_once()
    writer.send.assert_called_once_with(b"\0")
    for endpoint in (reader, writer):
        endpoint.__exit__.assert_called_once()
