"""Check what our MCP client sends, and what it accepts from a server."""

import json
import time
from types import SimpleNamespace

import pytest

from depositarai.api.shared import mcp, mcp_2025
from depositarai.transport.http import HTTPResponse
from tests.support.mcp_server import play, recorded, reply, result

DONE = {"content": [{"type": "text", "text": "done"}]}
FIND = {"name": "find", "arguments": {}}
HELLO = {"protocolVersion": "2025-06-18", "capabilities": {}}
HANDSHAKE = reply({"jsonrpc": "2.0", "id": 0, "result": HELLO})
LEGACY = recorded(2025)[0]["reply"]


@pytest.fixture(autouse=True)
def no_server_is_known(monkeypatch):
    monkeypatch.setattr(mcp, "KNOWN", set())
    monkeypatch.setattr(mcp_2025, "OLD", set())


@pytest.fixture
def server():
    """Start a server with these replies."""
    stops = []

    def started(*replies):
        address, got, stop = play(*replies)
        stops.append(stop)
        return address, got

    yield started
    for stop in stops:
        stop()


def ask(address, params=FIND, key="", seconds=5, method="tools/list"):
    deadline = time.monotonic() + seconds
    return mcp.Server(address, key, deadline).ask(method, **params)


def call(address, params=FIND):
    return ask(address, params, method="tools/call")


def methods(got):
    """Return what the server was asked, without the end of a session."""
    return [each["body"]["method"] for each in got if each["body"]]


def error(code, status=400, **more):
    said = {"code": code, "message": "Sorry", **more}
    return reply({"jsonrpc": "2.0", "id": 1, "error": said}, status)


@pytest.fixture
def exchange(monkeypatch):
    """Play replies at the transport boundary without opening a socket."""

    def play_replies(*answers):
        left, sent = iter(answers), []

        def send(self, request, **limits):
            sent.append(json.loads(request.body or "null"))
            answer = next(left)
            return HTTPResponse(
                answer["status"],
                tuple(answer["headers"].items()),
                answer["body"].encode(),
                request.url,
            )

        monkeypatch.setattr(mcp.UrllibTransport, "send", send)
        return "https://maps.example/mcp", sent

    return play_replies


@pytest.mark.parametrize(
    ("code", "status", "kind"),
    [
        (-32602, 200, "wrong_input"),
        (-32601, 404, "refused"),
        (-32603, 200, "failed"),
        (-32603, 500, "failed"),
    ],
)
def test_error_kind_follows_the_rpc_code(exchange, code, status, kind):
    address, _ = exchange(error(code, status))
    with pytest.raises(mcp.McpError) as caught:
        ask(address)
    assert caught.value.failure == kind


@pytest.mark.parametrize("wrong", [0, 2, True, 1.0, "1", None])
@pytest.mark.parametrize("old", [False, True])
def test_a_result_must_answer_this_call(exchange, old, wrong):
    start = []
    if old:
        start = [HANDSHAKE, reply("", 202)]
    address, sent = exchange(*start, reply({"id": wrong, "result": DONE}))
    (mcp_2025.OLD if old else mcp.KNOWN).add(address)
    with pytest.raises(mcp.McpError):
        call(address)
    assert sent[-1]["id"] == 1
    assert [message["method"] for message in sent] == (
        ["initialize", "notifications/initialized", "tools/call"]
        if old
        else ["tools/call"]
    )


def test_a_missing_id_is_not_a_result(exchange):
    address, _ = exchange(reply({"result": DONE}))
    with pytest.raises(mcp.McpError):
        ask(address)


@pytest.mark.parametrize(
    ("number", "code", "status"),
    [(2, -32602, 200), ("2", -32020, 400)],
)
def test_foreign_errors_give_only_the_http_status(
    exchange, number, code, status
):
    said = {"code": code, "message": "other"}
    address, sent = exchange(reply({"id": number, "error": said}, status))
    with pytest.raises(mcp.McpError, match=f"HTTP {status}"):
        ask(address)
    assert len(sent) == 1


def test_a_stream_with_only_a_wrong_id_is_rejected(exchange):
    event = json.dumps({"id": 2, "result": DONE})
    address, _ = exchange(reply(f"data: {event}\n\n"))
    with pytest.raises(mcp.McpError):
        ask(address)


def test_a_wrong_handshake_cannot_start_a_session(exchange):
    address, sent = exchange(result(HELLO), reply("", 202), result(DONE))
    mcp_2025.OLD.add(address)
    with pytest.raises(mcp.McpError):
        ask(address)
    assert [message["method"] for message in sent] == ["initialize"]
    assert address not in mcp_2025.OLD


@pytest.mark.parametrize(
    "hello",
    [
        result(HELLO),
        reply("", 429),
        reply("", 503),
        reply({"id": 0, "result": {"resultType": "input_required"}}),
    ],
)
def test_first_call_stops_at_a_refused_handshake(exchange, hello):
    address, sent = exchange(LEGACY, hello, result(DONE))
    with pytest.raises(mcp.McpError):
        call(address)
    assert [message["method"] for message in sent] == [
        "server/discover",
        "initialize",
    ]
    assert address not in mcp.KNOWN | mcp_2025.OLD


@pytest.mark.parametrize(
    "refusal",
    [
        reply("", 429),
        reply("", 503),
        error(-32020),
        error(-32022),
        error(-32022, data={"supported": "2025-11-25"}),
        error(-32022, data={"supported": ["2027-01-01"]}),
        reply({"id": 2, "result": {}}),
        result({"resultType": "input_required"}),
    ],
)
def test_first_call_stops_at_a_failed_discovery(exchange, refusal):
    address, sent = exchange(refusal, result(DONE), result(DONE))
    with pytest.raises(mcp.McpError):
        call(address)
    assert [message["method"] for message in sent] == ["server/discover"]
    assert address not in mcp.KNOWN | mcp_2025.OLD


THROUGH_NOTICE = ["server/discover", "initialize", "notifications/initialized"]


@pytest.mark.parametrize(
    ("notice", "expected_calls"),
    [
        (reply("", 429), THROUGH_NOTICE),
        (error(-32600, 200), THROUGH_NOTICE),
        (reply("", 202), [*THROUGH_NOTICE, "ping"]),
    ],
    ids=["notice-429", "notice-error", "accepted-notice-refused-ping"],
)
def test_first_call_stops_at_a_refused_notice_or_ping(
    exchange, notice, expected_calls
):
    address, sent = exchange(
        LEGACY,
        HANDSHAKE,
        notice,
        error(-32000, 503),
        HANDSHAKE,
        reply("", 202),
        result(DONE),
    )
    with pytest.raises(mcp.McpError):
        call(address)
    assert [message["method"] for message in sent] == expected_calls
    assert address not in mcp.KNOWN | mcp_2025.OLD


@pytest.mark.parametrize("number", [None, "server-error"])
def test_a_refusal_without_our_number_gives_its_reason(exchange, number):
    said = {"code": -32020, "message": "Header mismatch"}
    address, sent = exchange(reply({"id": number, "error": said}, 400))
    with pytest.raises(mcp.McpError, match="Header mismatch"):
        ask(address)
    assert len(sent) == 1


def test_a_result_without_our_number_is_no_result(exchange):
    address, _ = exchange(reply({"id": None, "result": DONE}))
    with pytest.raises(mcp.McpError, match="no MCP server"):
        ask(address)


def test_a_refused_call_is_never_replayed(exchange):
    address, sent = exchange(result({}), LEGACY, result(DONE))
    with pytest.raises(mcp.McpError):
        call(address)
    assert [message["method"] for message in sent] == [
        "server/discover",
        "tools/call",
    ]
    assert address not in mcp.KNOWN


def test_an_incomplete_ping_cannot_authorize_the_next_call(exchange):
    pending = result({"resultType": "input_required"})
    address, sent = exchange(
        LEGACY, HANDSHAKE, reply("", 202), pending, reply("", 429)
    )
    with pytest.raises(mcp.McpError):
        call(address)
    assert address not in mcp.KNOWN | mcp_2025.OLD
    with pytest.raises(mcp.McpError):
        call(address)
    assert sent[-1]["method"] == "server/discover"


@pytest.mark.parametrize(
    "refusal",
    [
        reply("", 429),
        reply("", 503),
        reply({"id": 0, "error": {"code": -32020}}, 400),
        error(-32020),
    ],
)
def test_a_cached_old_server_cannot_skip_a_refusal(exchange, refusal):
    address, sent = exchange(refusal, result(DONE))
    mcp_2025.OLD.add(address)
    with pytest.raises(mcp.McpError):
        call(address)
    assert [message["method"] for message in sent] == ["initialize"]


def test_a_cached_old_server_can_name_a_new_revision(exchange):
    error = {"code": -32022, "data": {"supported": [mcp.REVISION]}}
    address, sent = exchange(
        reply({"id": 0, "error": error}, 400), result(DONE)
    )
    mcp_2025.OLD.add(address)
    assert call(address) == DONE
    assert [message["method"] for message in sent] == [
        "initialize",
        "tools/call",
    ]


@pytest.mark.parametrize("use_handshake", [False, True])
def test_reply_finishes_an_open_event_stream(monkeypatch, use_handshake):
    address = "https://example.org/mcp"
    if use_handshake:
        mcp_2025.OLD.add(address)

    def open_stream(self, request, timeout):
        if request.method == "DELETE":
            return response(204, [])
        method = json.loads(request.data)["method"]
        if method == "notifications/initialized":
            return response(202, [b""])
        number = 0 if method == "initialize" else 1
        parts = [
            b'data: {"id":9,"result":{}}\r\n\r\n',
            b'data: {"id":' + str(number).encode() + b",\r",
            b'\ndata: "result":{"tools":[]}}\r\n\r\n',
        ]
        return response(200, parts)

    def response(status, parts):
        def read(size):
            if not parts:
                raise TimeoutError
            return parts.pop(0)

        return SimpleNamespace(
            code=status,
            headers={"Content-Type": "text/event-stream; charset=utf-8"},
            geturl=lambda: address,
            read1=read,
            close=lambda: None,
        )

    monkeypatch.setattr(mcp.UrllibTransport, "_open", open_stream)
    monkeypatch.setattr(
        "depositarai.transport.http._set_read_timeout", lambda *args: None
    )
    assert ask(address) == {"tools": []}


def test_only_the_first_event_can_have_a_bom():
    answer = b'data: {"id":1,"result":{}}\r\n\r\n'
    prefix = b"\xef\xbb\xbf"
    stream = mcp._EventStream(1)
    for part in (prefix[:1], prefix[1:], answer[:-2]):
        assert not stream.done(part)
    assert stream.done(answer[-2:])
    assert stream.reply.result == {}
    assert mcp._find_reply(prefix + answer, 1).result == {}
    stream = mcp._EventStream(1)
    assert not stream.done(b": comment\n\n" + prefix + answer)


@pytest.mark.parametrize("foreign", ["2", "1", True, 1.0, 2, "server-error"])
def test_foreign_errors_do_not_stop_the_next_answer(foreign):
    error = json.dumps({"id": foreign, "error": {"code": -32602}})
    data = f"data: {error}\n\ndata: {result(DONE)['body']}\n\n".encode()
    stream = mcp._EventStream(1)
    assert stream.done(data)
    assert stream.reply.result == DONE
    assert mcp._find_reply(data, 1).result == DONE


@pytest.mark.parametrize("fields", [{}, {"id": None}])
def test_unnumbered_error_is_a_refusal(fields):
    error = json.dumps({**fields, "error": {"code": -32700}})
    data = f"data: {error}\n\n".encode()
    stream = mcp._EventStream(1)
    assert stream.done(data)
    assert stream.reply.error.code == -32700


def test_a_stream_skips_other_ids_including_errors(exchange):
    first = json.dumps({"id": 2, "error": {"code": -32601}})
    stream = f"data: {first}\n\ndata: {result(DONE)['body']}\n\n"
    address, _ = exchange(reply(stream, content_type="text/event-stream"))
    assert ask(address) == DONE


def test_a_notice_has_no_id_and_cannot_receive_a_result(exchange):
    address, sent = exchange(result(DONE))
    client = mcp.Server(address, "", time.monotonic() + 5)
    answer = client.post({}, "notifications/initialized")
    assert "id" not in sent[0]
    assert answer.reply.result is None


@pytest.mark.parametrize("revision", [2026, 2025])
def test_recorded_answers_match_their_requests(exchange, revision):
    exchanges = recorded(revision)
    address, sent = exchange(*(each["reply"] for each in exchanges))
    assert len(ask(address, {})["tools"]) == 2
    for query in ("lake", "sea"):
        params = {"name": "search_places", "arguments": {"query": query}}
        assert call(address, params)
    assert sent == [each["request"]["body"] for each in exchanges]


@pytest.mark.parametrize("revision", [2026, 2025])
def test_a_real_server_has_accepted_these_requests(server, revision):
    exchanges = recorded(revision)
    address, got = server(*(each["reply"] for each in exchanges))
    [search, _delete] = ask(address, {})["tools"]
    assert search["annotations"] == {"readOnlyHint": True}
    lake, sea = (
        call(address, {"name": "search_places", "arguments": {"query": query}})
        for query in ("lake", "sea")
    )
    names = [place["name"] for place in lake["structuredContent"]["result"]]
    assert names == ["Small Lake", "Lake Park"]
    assert sea["isError"] is True
    kinds = {each["headers"]["content-type"] for each in got}
    assert kinds == {"application/json"}
    wanted = [each["request"] for each in exchanges]
    for each in wanted:
        headers = each["headers"].items()
        each["headers"] = {name.lower(): value for name, value in headers}
    assert got == wanted


def test_other_messages_of_a_stream_come_before_the_result(server):
    first = {"jsonrpc": "2.0", "method": "notifications/progress"}
    last = json.dumps({"id": 1, "result": DONE}, indent=1)
    lines = "".join(f"data: {line}\r\n" for line in last.splitlines())
    stream = f": hello\r\n\r\ndata: {json.dumps(first)}\r\n\r\n{lines}\r\n"
    address, _ = server(reply(stream, content_type="text/event-stream"))
    assert ask(address) == DONE


@pytest.mark.parametrize(
    ("answer", "words"),
    [
        (reply("", 401), r"^it refuses the key, or wants one \(HTTP 401\)$"),
        (reply("", 307, location="/mcp/"), "^it sends us to another address"),
        ({**result(DONE), "status": 307}, "^it sends us to another address"),
        ({**result(DONE), "status": 500}, r"or it fails \(HTTP 500\)$"),
        (reply("<html>"), r"^it is no MCP server, or it fails \(HTTP 200\)$"),
        (reply("[" * 9999), "^it is no MCP server"),
        (reply({"result": [1]}), "^it is no MCP server"),
        (error(-32602, 200), "^it says: -32602 'Sorry'$"),
        (error(-32020), "^it says: -32020 'Sorry'$"),
        (error(-32601, 404), "^it says: -32601 'Sorry'$"),
        (error(-32022, data={"supported": ["2027-01-01"]}), "^it says: -32"),
        (result({"resultType": "input_required"}), "asks a question back"),
        (result({"text": "x" * 256 * 1024}), "more than 256 KB$"),
    ],
)
def test_a_server_that_gives_no_result_gets_no_second_request(
    server, answer, words
):
    address, got = server(answer)
    with pytest.raises(mcp.McpError, match=words):
        ask(address)
    assert len(got) == 1


def test_nobody_answers():
    address, _, stop = play()
    stop()
    with pytest.raises(mcp.McpError, match="^no answer, or one with more"):
        ask(address)


def test_the_key_goes_only_to_the_server(server):
    key = 'a"b\\c'
    address, got = server(result(DONE), error(-32602, message=f"no {key}"))
    ask(address, key=key)
    assert got[0]["headers"]["authorization"] == f"Bearer {key}"
    # Some servers name in an error what they have got.
    with pytest.raises(mcp.McpError, match="^its reply contains the key"):
        ask(address, key=key)
    assert "key-1" not in repr(mcp.Server(address, "key-1", 0))


@pytest.mark.parametrize(
    "notice", [error(-32600, 403), reply("", 503), error(-32600, 200)]
)
def test_a_refused_initialization_notice_stops_the_call(monkeypatch, notice):
    address = "https://maps.example/mcp"
    mcp_2025.OLD.add(address)
    sent = []

    def send(self, request, **limits):
        method = json.loads(request.body)["method"] if request.body else ""
        sent.append(method or request.method)
        answer = {
            "initialize": {
                **HANDSHAKE,
                "headers": {"Mcp-Session-Id": "s-1"},
            },
            "notifications/initialized": notice,
        }.get(method, result(DONE))
        return HTTPResponse(
            answer["status"],
            tuple(answer["headers"].items()),
            answer["body"].encode(),
            request.url,
        )

    monkeypatch.setattr(mcp.UrllibTransport, "send", send)
    with pytest.raises(mcp.McpError):
        ask(address)
    assert sent == ["initialize", "notifications/initialized", "DELETE"]


def test_all_requests_together_have_one_deadline(server, monkeypatch):
    seconds, limits = iter(range(100, 110)), []
    clock = SimpleNamespace(monotonic=lambda: next(seconds))
    monkeypatch.setattr(mcp, "time", clock)
    send = mcp.UrllibTransport.send

    def noted(self, request, **options):
        limits.append(options["timeout"])
        return send(self, request, **options)

    monkeypatch.setattr(mcp.UrllibTransport, "send", noted)
    hello, noticed = HANDSHAKE, reply("", 202)
    address, _ = server(LEGACY, hello, noticed, result(DONE))
    old = mcp.Server(address, "", 130)
    assert old.ask("tools/list", **FIND) == DONE
    assert limits == [30, 29, 28, 27]


def test_discovery_can_use_up_the_budget_before_a_call(monkeypatch):
    clock = iter([10, 11])
    monkeypatch.setattr(mcp, "time", SimpleNamespace(monotonic=clock.__next__))
    sent = []

    def send(self, request, **limits):
        sent.append(json.loads(request.body)["method"])
        return HTTPResponse(200, (), b'{"id":1,"result":{}}', request.url)

    monkeypatch.setattr(mcp.UrllibTransport, "send", send)
    client = mcp.Server("https://example.test/mcp", "", 11)
    with pytest.raises(TimeoutError):
        client.ask("tools/call", **FIND)
    assert sent == ["server/discover"]


def test_only_a_successful_reply_counts_as_a_result(monkeypatch):
    def send(self, request, **limits):
        return HTTPResponse(202, (), b'{"id":1,"result":{}}', request.url)

    monkeypatch.setattr(mcp.UrllibTransport, "send", send)
    with pytest.raises(mcp.McpError, match="HTTP 202"):
        ask("https://example.test/mcp")


def test_a_server_that_hangs_is_given_up(server):
    address, got = server({**result(DONE), "open": 60})
    with pytest.raises(TimeoutError):
        ask(address, seconds=0.2)
    # We gave up while the server still held the connection open.
    assert not any("closed" in request for request in got)


def test_an_older_server_is_asked_in_its_own_way_until_it_is_new(server):
    session = {"mcp_session_id": "s-1"}
    hello = {**HANDSHAKE, "headers": session}
    gone = reply("", 405)
    newer = {"code": -32022, "data": {"supported": [mcp.REVISION]}}
    address, got = server(
        *(LEGACY, hello, reply("", 202), result(DONE), gone),
        # It has forgotten the session, and has no other one.
        *(HANDSHAKE, reply("", 202), error(-32001, 404)),
        # Now it is new, so it knows no handshake any more.
        *(reply({"id": 0, "error": newer}, 400), result(DONE)),
    )
    assert ask(address) == DONE
    assert [each["verb"] for each in got] == [*["POST"] * 4, "DELETE"]
    for each in got[2:5]:
        assert each["headers"]["mcp-session-id"] == "s-1"
        assert each["headers"]["mcp-protocol-version"] == "2025-06-18"
    with pytest.raises(mcp.McpError, match="^it says: -32001"):
        ask(address)
    assert len(got) == 8
    assert got[5]["body"]["method"] == "initialize"
    # An older server refuses a number that it has seen in the session.
    assert [each["body"].get("id") for each in got[1:4]] == [0, None, 1]
    assert "mcp-session-id" not in got[7]["headers"]
    assert ask(address) == DONE
    assert got[9]["headers"]["mcp-method"] == "tools/list"
    assert not mcp_2025.OLD


def test_a_newer_server_can_ask_for_an_older_revision(server):
    old = error(-32022, data={"supported": ["2025-06-18"]})
    hello = {**HANDSHAKE, "headers": {"mcp_session_id": "s-1"}}
    address, got = server(old, hello, reply("", 202), result(DONE), None)
    # The end of the session fails, but the result is there.
    assert ask(address) == DONE
    assert len(got) == 5


def test_a_call_that_fails_is_not_sent_again(server):
    address, got = server(result({}), result(DONE), LEGACY)
    assert call(address) == DONE
    # The server may have done its work before it says this.
    with pytest.raises(mcp.McpError, match="it says: -32600"):
        call(address)
    assert methods(got) == ["server/discover", "tools/call", "tools/call"]
    # The next call asks again which revision the server knows.
    assert address not in mcp.KNOWN


@pytest.mark.parametrize(
    "unknown",
    [
        LEGACY,
        reply("", 400),
        error(-32000),
        error(-32601, 404),
        error(-32601, 200),
        error(-32022, data={"supported": ["2025-06-18"]}),
    ],
)
def test_an_older_server_gets_each_call_once(exchange, unknown):
    hello, noticed = HANDSHAKE, reply("", 202)
    address, sent = exchange(
        *(unknown, hello, noticed, result({})),
        *(hello, noticed, result(DONE)),
        *(hello, noticed, error(-32000)),
    )
    assert call(address) == DONE
    with pytest.raises(mcp.McpError, match="Sorry"):
        call(address)
    begin = ["initialize", "notifications/initialized"]
    asked = ["server/discover", *begin, "ping"]
    assert [message["method"] for message in sent] == [
        *asked,
        *(begin + ["tools/call"]) * 2,
    ]
