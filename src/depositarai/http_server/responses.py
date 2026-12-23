"""Render Django JSON responses at the raw ASGI request boundary."""

from django.http import JsonResponse

from depositarai.http_server.settings import configure


def json_response(data, *, status=200, headers=None):
    """Adapt a bounded JSON response for middleware before Django dispatch."""
    configure()
    return asgi_response(
        JsonResponse(
            data,
            status=status,
            headers=headers,
            json_dumps_params={"ensure_ascii": False, "allow_nan": False},
        )
    )


def with_headers(send, headers):
    """Set these headers on the response instead of the application's own."""
    names = {name for name, _ in headers}

    async def send_with_headers(message):
        if message["type"] == "http.response.start":
            kept = [
                (name, value)
                for name, value in message.get("headers", [])
                if name.lower() not in names
            ]
            message = {**message, "headers": [*kept, *headers]}
        await send(message)

    return send_with_headers


def asgi_response(response):
    """Send an already rendered, non-streaming response at the boundary."""

    async def send_response(scope, receive, send):
        del scope, receive
        await send(
            {
                "type": "http.response.start",
                "status": response.status_code,
                "headers": [
                    (name.lower().encode("ascii"), value.encode("latin-1"))
                    for name, value in response.items()
                ],
            }
        )
        await send({"type": "http.response.body", "body": response.content})

    return send_response
