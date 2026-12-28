"""Check requests at the boundary that the API and the website share."""

import asyncio

import pytest

from depositarai.http_server.body import BodyError, json_body, request_headers
from depositarai.http_server.responses import with_headers

JSON = {b"content-type": "application/json"}
SENT = {**JSON, b"content-length": "2"}


@pytest.mark.parametrize(
    ("limit", "headers", "status"),
    [
        (0, {b"content-length": "1"}, 400),
        (0, {b"content-length": "00"}, 400),
        (0, {b"content-length": ""}, 400),
        (0, {b"transfer-encoding": "chunked"}, 400),
        (9, {}, 415),
        (9, {**SENT, b"content-type": " application/json"}, 415),
        (9, {**SENT, b"content-type": "application/jsonp"}, 415),
        (9, {**SENT, b"content-type": "text/plain, application/json"}, 415),
        (9, {**SENT, b"content-encoding": ""}, 415),
        (9, JSON, 411),
        (9, {**JSON, b"content-length": "02"}, 411),
        (9, {**JSON, b"content-length": "+2"}, 411),
        (9, {**JSON, b"content-length": "2 "}, 411),
        (9, {**JSON, b"content-length": "\xb2"}, 411),
        (9, {**JSON, b"content-length": "2, 2"}, 411),
        (9, {**JSON, b"content-length": "100000000"}, 411),
        (9, {**JSON, b"content-length": "99999999"}, 413),
        (9, {**JSON, b"content-length": "10"}, 413),
    ],
)
def test_headers_refuse_a_body_before_it_is_read(limit, headers, status):
    async def unread():
        pytest.fail("The body was read")

    with pytest.raises(BodyError) as refused:
        asyncio.run(json_body(unread, headers, limit=limit))
    assert refused.value.status == status
    # The log tells an operator whether a body was too long or broken.
    assert (refused.value.reason == "body_limit") == (status == 413)


@pytest.mark.parametrize(
    ("limit", "headers", "body", "status"),
    [
        (0, {}, b"", None),
        (0, {b"content-length": "0"}, b"", None),
        (0, {}, b"x", 400),
        (2, SENT, b"{}", None),
        (
            9,
            {**SENT, b"content-type": "Application/JSON;charset=x"},
            b"{}",
            None,
        ),
        (9, SENT, b"{} ", 400),
        (9, SENT, b"{", 400),
        (9, {**JSON, b"content-length": "3"}, b"{}", 400),
        (9, {**JSON, b"content-length": "0"}, b"", 400),
        (9, {**JSON, b"content-length": "3"}, b"NaN", 400),
        (9, SENT, b"\xff\xff", 400),
        (19, {**JSON, b"content-length": "13"}, b'{"a":1,"a":2}', 400),
        (16384, {**JSON, b"content-length": "16384"}, b"[" * 16384, 400),
    ],
)
def test_a_body_is_json_of_the_declared_length(limit, headers, body, status):
    async def receive():
        return {"type": "http.request", "body": body}

    read = json_body(receive, headers, limit=limit)
    if status is None:
        assert asyncio.run(read) == body
    else:
        with pytest.raises(BodyError) as refused:
            asyncio.run(read)
        assert refused.value.status == status


@pytest.mark.parametrize(
    ("raw", "ambiguous"),
    [
        ([(b"origin", b"a"), (b"host", b"\xff"), (b"cookie", b"c")], False),
        ([(b"cookie", b"a"), (b"cookie", b"b")], False),
        (
            [(b"accept", b"text/plain"), (b"accept", b"application/json")],
            False,
        ),
        ([(b"Origin", b"a")], True),
        *(
            ([(name, b"a"), (b"accept", b"b"), (name, b"a")], True)
            for name in (
                b"authorization",
                b"content-length",
                b"content-type",
                b"host",
                b"origin",
                b"x-search-turn",
            )
        ),
    ],
)
def test_a_name_that_must_be_unique_is_ambiguous_when_repeated(raw, ambiguous):
    headers, found = request_headers(raw)
    assert found is ambiguous
    assert headers == {name: value.decode("latin-1") for name, value in raw}


def test_body_timeout_is_distinct_from_malformed_json():
    async def stalled():
        raise TimeoutError

    with pytest.raises(BodyError) as refused:
        asyncio.run(json_body(stalled, SENT, limit=2))
    assert refused.value.status == 408


def test_our_response_headers_replace_those_of_the_application():
    sent = []

    async def send(message):
        sent.append(message)

    own = {
        "type": "http.response.start",
        "headers": [(b"Cache-Control", b"public"), (b"a", b"1"), (b"a", b"2")],
    }
    ours = ((b"cache-control", b"no-store"), (b"x-frame", b"no"))
    body = {"type": "http.response.body"}
    respond = with_headers(send, ours)
    asyncio.run(respond(own))
    asyncio.run(respond({"type": "http.response.start"}))
    asyncio.run(respond(body))
    assert sent == [
        {**own, "headers": [(b"a", b"1"), (b"a", b"2"), *ours]},
        {"type": "http.response.start", "headers": list(ours)},
        body,
    ]
