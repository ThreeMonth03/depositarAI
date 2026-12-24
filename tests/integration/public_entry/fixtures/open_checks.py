"""Open browser checks at Anubis, from the network of its container."""

import sys
from contextlib import closing
from http.client import HTTPConnection

# As the edge sends them, with the longest browser's name. Anubis doesn't open
# a check for every client without gzip.
HEADERS = {
    "Accept-Encoding": "gzip",
    "Host": "public.test:9443",
    "User-Agent": "<" * 256,
    "X-Forwarded-Host": "public.test:9443",
    "X-Forwarded-Proto": "https",
    "X-Real-IP": "192.0.2.77",
}


def main():
    with closing(HTTPConnection("127.0.0.1", 8923, timeout=10)) as anubis:
        for _ in range(int(sys.argv[1])):
            anubis.request("GET", "/?redir=/", headers=HEADERS)
            with anubis.getresponse() as response:
                response.read()
            if response.status != 403:
                sys.exit(f"Anubis answered {response.status}")


if __name__ == "__main__":
    main()
