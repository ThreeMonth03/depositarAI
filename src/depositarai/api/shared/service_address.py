"""Find the private IPv4 address of a known Service of the site."""

import ipaddress
import socket
from contextvars import ContextVar

from depositarai.transport.http import is_private_ipv4

RERANKERS = ("reranker", "reranker-2")
# The copy that a call goes to. It follows the task into the worker thread.
reranker_service = ContextVar("reranker_service", default=RERANKERS[0])


def service_address(host: str, port: int) -> str:
    if (host, port) not in {
        ("scope-model", 11434),
        ("question-model", 11434),
        ("answer-model", 11434),
        *((name, 8001) for name in RERANKERS),
        ("opensearch-search", 9200),
        ("filtered-embedding", 11434),
    }:
        raise ValueError("unapproved service")
    addresses = {
        item[4][0]
        for item in socket.getaddrinfo(
            host, port, family=socket.AF_INET, type=socket.SOCK_STREAM
        )
    }
    if len(addresses) != 1:
        raise ValueError("ambiguous service address")
    address = ipaddress.ip_address(addresses.pop())
    if not is_private_ipv4(address):
        raise ValueError("service is outside the private network")
    return f"http://{address}:{port}"
