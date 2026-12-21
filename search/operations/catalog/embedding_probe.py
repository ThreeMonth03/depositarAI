"""Read one bounded loopback reply in the sealed OpenSearch namespace."""

import http.client
import sys


def main(path: str, timeout: float) -> None:
    limit = 2 * 1024**2
    body = sys.stdin.buffer.read(limit + 1)
    if len(body) > limit:
        raise SystemExit(1)
    client = http.client.HTTPConnection("127.0.0.1", 11434, timeout=timeout)
    client.request(
        "POST" if body else "GET",
        path,
        body or None,
        {"Content-Type": "application/json"},
    )
    reply = client.getresponse()
    data = reply.read(limit + 1)
    if reply.status != 200 or len(data) > limit:
        raise SystemExit(1)
    sys.stdout.buffer.write(data)


if __name__ == "__main__":
    main(sys.argv[1], float(sys.argv[2]))
