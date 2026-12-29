"""Check command cancellation, timeouts and Redis store failures."""

import asyncio
import socket
import unittest
from unittest import mock

from redis.exceptions import TimeoutError as RedisTimeoutError

from depositarai.website_backend.redis_sessions import RedisSessions
from depositarai.website_backend.sessions import SessionError


async def receive_get(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> bytes:
    while True:
        count = int((await reader.readline())[1:])
        fields = []
        for _ in range(count):
            size = int((await reader.readline())[1:])
            fields.append((await reader.readexactly(size + 2))[:-2])
        if fields[0] == b"GET":
            return fields[1]
        if fields[0] not in (b"AUTH", b"CLIENT"):
            raise AssertionError("Unexpected Redis command")
        writer.write(b"+OK\r\n")
        await writer.drain()


class RedisCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_command_cannot_supply_the_next_reply(self):
        store = RedisSessions("fixture", "fixture")
        self.addAsyncCleanup(store.close)
        store.redis.connection_pool.max_connections = 1
        peers = asyncio.Queue()
        open_stream = asyncio.open_connection

        async def connect(**options):
            client, server = socket.socketpair()
            reader, writer = await open_stream(sock=client)
            # Unix sockets have no TCP_NODELAY option.
            self.enterContext(
                mock.patch.object(
                    writer.transport, "get_extra_info", return_value=None
                )
            )
            peer = await open_stream(sock=server)
            self.addCleanup(peer[1].close)
            peers.put_nowait(peer)
            return reader, writer

        first, second = map(store._key, ("a", "b"))
        with mock.patch.object(asyncio, "open_connection", connect):
            async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
                pending = tasks.create_task(store._call("GET", first))
                reader, writer = await peers.get()
                self.assertEqual(
                    first.encode(), await receive_get(reader, writer)
                )
                pending.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
                # A's reply is still held. Its socket must already be closed.
                self.assertEqual(b"", await reader.read())

                pending = tasks.create_task(store._call("GET", second))
                reader, writer = await peers.get()
                self.assertEqual(
                    second.encode(), await receive_get(reader, writer)
                )
                writer.write(b"$8\r\nrecord B\r\n")
                await writer.drain()
                self.assertEqual(b"record B", await pending)

    async def test_command_timeout_closes_connection_without_retry(self):
        store = RedisSessions("depositarai.test", "fixture")
        self.addAsyncCleanup(store.close)
        pool = store.redis.connection_pool
        connection = pool.make_connection()
        with (
            mock.patch.object(pool, "get_connection", return_value=connection),
            mock.patch.object(pool, "release"),
            mock.patch.object(connection, "disconnect") as disconnect,
            mock.patch.object(
                store.redis,
                "_send_command_parse_response",
                side_effect=RedisTimeoutError,
            ) as command,
        ):
            with self.assertRaises(SessionError) as failure:
                await store._call("GET", "fixture")
            self.assertEqual(
                failure.exception.code, "session_store_unavailable"
            )
            command.assert_awaited_once()
            disconnect.assert_awaited_once()

    async def test_disabled_trace_index_reports_capture_unavailable(self):
        store = RedisSessions("depositarai.test", "fixture")
        self.addAsyncCleanup(store.close)
        with self.assertRaises(SessionError) as failure:
            _ = store.trace_allowance_index
        self.assertEqual(failure.exception.code, "capture_unavailable")

    async def test_missing_state_array_reports_store_unavailable(self):
        store = RedisSessions("depositarai.test", "fixture")
        self.addAsyncCleanup(store.close)
        with mock.patch.object(store, "_script", return_value=None):
            with self.assertRaises(SessionError) as failure:
                await store._load_turn("fixture", None)
            self.assertEqual(
                failure.exception.code, "session_store_unavailable"
            )
