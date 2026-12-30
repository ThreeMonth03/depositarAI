"""Find the private IPv4 address of a known Service of the site."""

import ipaddress
import socket

from depositarai.transport.http import is_private_ipv4


def service_address(host: str, port: int) -> str:
    if (host, port) not in {
        ("scope-model", 11434),
        ("answer-model", 11434),
        ("reranker", 8001),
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
