"""Stop a test before it reaches the internet.

conftest.py runs this file. Python also loads it when a test starts another
Python program, because conftest.py puts this folder on PYTHONPATH.
"""

import sys
from ipaddress import ip_address

LOOKUPS = {"socket.getaddrinfo", "socket.gethostbyname"}
CONNECTIONS = {"socket.connect", "socket.sendto", "socket.sendmsg"}


def is_public(host):
    try:
        return ip_address(host).is_global
    except ValueError:
        return host not in {"", "localhost"}


def refuse_internet(event, arguments):
    if event in LOOKUPS:
        host = arguments[0]
    elif event in CONNECTIONS and isinstance(arguments[1], tuple):
        host = arguments[1][0]
    else:
        return
    if isinstance(host, bytes):
        host = host.decode()
    if isinstance(host, str) and is_public(host):
        raise RuntimeError(
            f"A test tried to reach {host}. Tests may connect only to this "
            "machine and to private networks. Give the test a stand-in."
        )


sys.addaudithook(refuse_internet)
