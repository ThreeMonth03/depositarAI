"""Abortable channel lifetime does not depend on HTTPConnection.sock
retention."""

import socket
import unittest
from unittest.mock import Mock, patch

from depositarai.operations.shared.bounded_http import AbortableConnection


class Connection(AbortableConnection):
    def __init__(self):
        self._init_abortable()
        self.sock = None
        self.close = Mock()


class AbortableConnectionTests(unittest.TestCase):
    def test_abort_retains_channel_even_after_http_clears_sock(self):
        connection, channel = Connection(), Mock()
        connection._publish_channel(channel)
        connection.sock = None
        connection.abort()
        channel.shutdown.assert_called_once_with(socket.SHUT_RDWR)
        channel.close.assert_called_once()
        self.assertTrue(connection._aborted.is_set())

    def test_abort_before_connect_rejects_and_closes_published_socket(self):
        connection, channel = Connection(), Mock()
        connection.abort()
        with self.assertRaises(TimeoutError):
            connection._publish_channel(channel)
        channel.shutdown.assert_called_once_with(socket.SHUT_RDWR)
        channel.close.assert_called_once()

    def test_tls_replacement_is_the_watchdog_handle(self):
        connection, raw, tls = Connection(), Mock(), Mock()
        connection._publish_channel(raw)
        connection._publish_channel(tls)
        connection.abort()
        raw.shutdown.assert_not_called()
        tls.shutdown.assert_called_once_with(socket.SHUT_RDWR)

    def test_shutdown_failure_still_closes_channel(self):
        connection, channel = Connection(), Mock()
        channel.shutdown.side_effect = OSError("closed peer")
        connection._publish_channel(channel)
        connection.abort()
        channel.close.assert_called_once()

    def test_finish_releases_once_after_response_was_closed(self):
        connection, channel = Connection(), Mock()
        connection._publish_channel(channel)
        connection.finish()
        connection.finish()
        channel.close.assert_called_once()
        self.assertIsNone(connection._active_channel)

    def test_finish_releases_channel_even_if_parent_close_is_interrupted(self):
        connection, channel = Connection(), Mock()
        connection._publish_channel(channel)
        connection.close.side_effect = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            connection.finish()
        channel.close.assert_called_once()
        self.assertIsNone(connection._active_channel)

    def connect(self, connection, failures, timeout):
        """Connect with one fake socket for each address."""
        channels = [Mock() for _ in failures]
        for channel, failure in zip(channels, failures):
            channel.connect.side_effect = failure
        addresses = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.1", port))
            for port in range(len(failures))
        ]
        with patch.object(socket, "socket", side_effect=channels) as opened:
            try:
                result = connection._connect_first(addresses, timeout)
            except OSError as error:
                result = error
        return result, channels, opened.call_count

    def test_refused_address_is_closed_before_the_next_one_connects(self):
        connection = Connection()
        result, channels, opened = self.connect(
            connection,
            (ConnectionRefusedError(), None, None),
            Mock(side_effect=(5, 3)),
        )
        self.assertIs(channels[1], result)
        self.assertIs(channels[1], connection._active_channel)
        self.assertEqual(2, opened)
        channels[0].settimeout.assert_called_once_with(5)
        channels[0].close.assert_called_once_with()
        channels[1].settimeout.assert_called_once_with(3)
        channels[1].connect.assert_called_once_with(("192.0.2.1", 1))
        channels[1].close.assert_not_called()

    def test_last_failure_is_raised_when_no_address_accepts(self):
        failures = (ConnectionRefusedError("first"), TimeoutError("last"))
        result, channels, _ = self.connect(Connection(), failures, lambda: 5)
        self.assertIs(failures[1], result)
        for channel in channels:
            channel.close.assert_called_once_with()
        self.assertIsInstance(
            self.connect(Connection(), (), lambda: 5)[0], OSError
        )

    def test_expired_deadline_opens_no_further_socket(self):
        expired = TimeoutError("deadline")
        result, _, opened = self.connect(
            Connection(),
            (ConnectionRefusedError(), None),
            Mock(side_effect=(5, expired)),
        )
        self.assertIs(expired, result)
        self.assertEqual(1, opened)

    def test_aborted_connection_never_connects(self):
        connection = Connection()
        connection.abort()
        result, channels, _ = self.connect(connection, (None,), lambda: 5)
        self.assertIsInstance(result, TimeoutError)
        channels[0].connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
