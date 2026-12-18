"""Print one generation header from the target's private BFF."""

import json
import sys
from http.client import HTTPConnection


def main():
    authority, key, path, header = json.load(sys.stdin)
    connection = HTTPConnection("127.0.0.1", 8000, timeout=5)
    connection.request(
        "GET", path, headers={"Host": authority, "X-Depositar-Edge-Key": key}
    )
    reply = connection.getresponse()
    if reply.status == 200:
        print(reply.getheader(header, ""))


if __name__ == "__main__":
    main()
