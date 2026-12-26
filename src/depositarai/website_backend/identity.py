"""Validate the entrance's principal and descriptive access policy."""

import hashlib
import hmac
import ipaddress
import re
import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from depositarai.api.shared.admission import NETWORK_HEADER
from depositarai.secrets import read_secret

from .sessions import SessionError

# The entrance names each counted turn with a random nonce and releases its
# quota only for a 429 that carries this proof of that nonce.
QUOTA_NONCE = b"x-depositar-quota-nonce"
QUOTA_REFUND = "X-Depositar-Quota-Refund"
# The source network the entrance counts a request under, in canonical CIDR
# form such as 203.0.113.0/24 or 2001:db8:abcd::/48. The entrance drops any
# browser copy, so only an edge-authenticated request is trusted with it.
CLIENT_NETWORK = NETWORK_HEADER.lower().encode("ascii")
EDGE_KEY = b"x-depositar-edge-key"
# The entrance reports an IPv4 /24 or an IPv6 /48; it reports a 6to4 address
# as the IPv4 network it carries.
NETWORK_PREFIXES = {4: 24, 6: 48}
SIX_TO_FOUR = ipaddress.IPv6Network("2002::/16")
EDGE_PEER_NETWORKS = tuple(
    ipaddress.ip_network(network)
    for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


def private_edge_peer(client: tuple[str, int] | None):
    """Check the actual socket peer on the private IPv4 deployment network."""
    if not client:
        return False
    try:
        address = ipaddress.ip_address(client[0])
    except ValueError:
        return False
    return any(address in network for network in EDGE_PEER_NETWORKS)


def client_network(headers: Iterable[tuple[bytes, bytes]]):
    """Return the entrance's canonical source network, or None without one.

    Only one exact, canonical network of the entrance's prefix lengths is
    accepted, so equal networks always yield equal keys.

    :param headers: raw ASGI request headers of an edge-authenticated call.
    :raises ValueError: for a repeated, oversized or non-canonical value, or
        one the entrance never reports.
    """
    values = [
        value for name, value in headers if name.lower() == CLIENT_NETWORK
    ]
    if not values:
        return None
    if len(values) != 1 or len(values[0]) > 64:
        raise ValueError("invalid client network")
    text = values[0].decode("ascii")
    network = ipaddress.ip_network(text, strict=True)
    # A zone names a local interface, not another source network.
    if "%" in text or str(network) != text:
        raise ValueError("non-canonical client network")
    if network.prefixlen != NETWORK_PREFIXES[network.version] or (
        isinstance(network, ipaddress.IPv6Network)
        and network.subnet_of(SIX_TO_FOUR)
    ):
        raise ValueError("unexpected client network")
    return text


@dataclass(frozen=True)
class Principal:
    kind: Literal["private", "guest"]
    subject: str | None = None

    def __post_init__(self):
        if self.kind == "private":
            if self.subject is not None:
                raise ValueError("private principal cannot have a subject")
        elif self.kind != "guest" or (
            not isinstance(self.subject, str)
            or re.fullmatch(r"[0-9a-f]{64}", self.subject) is None
        ):
            raise ValueError("invalid public principal")

    @property
    def owner(self) -> str | None:
        return (
            None if self.kind == "private" else f"{self.kind}:{self.subject}"
        )


@dataclass(frozen=True)
class AccessIdentity:
    principal: Principal
    mode: Literal["private", "anonymous"]
    turns: int | None = None
    window_seconds: int | None = None
    # The entrance's source network; never part of the browser payload.
    network: str | None = None

    def payload(self):
        """Limits describe policy; this read never checks or spends quota."""
        return {
            "mode": self.mode,
            "principal": {
                "kind": self.principal.kind,
                "id": self.principal.subject,
            },
            "access_verified": True,
            "limits": {
                "turns": self.turns,
                "window_seconds": self.window_seconds,
            },
        }


class EdgeIdentity:
    def __init__(self, secret_file: Path | None = None):
        # Read once at startup, before serving or allocating browser sessions.
        self.secret = None if secret_file is None else read_secret(secret_file)

    @property
    def required(self):
        return self.secret is not None

    def check_key(self, headers: Iterable[tuple[bytes, bytes]]):
        values = [value for name, value in headers if name.lower() == EDGE_KEY]
        secret = self.secret
        if (
            secret is None
            or len(values) != 1
            or not secrets.compare_digest(values[0], secret.encode("ascii"))
        ):
            raise SessionError(401, "authentication_required")

    def authenticate(self, headers: Iterable[tuple[bytes, bytes]]):
        if not self.required:
            return AccessIdentity(Principal("private"), "private")
        self.check_key(headers)
        expected = {
            b"x-depositar-subject": [],
            b"x-depositar-principal-kind": [],
            b"x-depositar-access-mode": [],
            b"x-depositar-turn-limit": [],
            b"x-depositar-window-seconds": [],
        }
        for name, value in headers:
            if name.lower() in expected:
                expected[name.lower()].append(value)
        if any(len(values) != 1 for values in expected.values()):
            raise SessionError(401, "authentication_required")
        try:
            values = {
                name: entries[0].decode("ascii")
                for name, entries in expected.items()
            }
            kind = values[b"x-depositar-principal-kind"]
            mode = values[b"x-depositar-access-mode"]
            if kind != "guest" or mode != "anonymous":
                raise ValueError("invalid public access mode")
            principal = Principal(kind, values[b"x-depositar-subject"])
            turns = self._limit(values[b"x-depositar-turn-limit"], 1, 10000)
            window = self._limit(
                values[b"x-depositar-window-seconds"], 60, 604800
            )
            network = client_network(headers)
            # The guest-only entrance counts every request by network, so
            # one without it was not counted as the entrance intends.
            if network is None:
                raise ValueError("missing client network")
        except ValueError:
            raise SessionError(401, "authentication_required") from None
        return AccessIdentity(principal, mode, turns, window, network)

    def refund_proof(self, headers: Iterable[tuple[bytes, bytes]]):
        """Prove to the entrance that this request's turn never ran.

        Call only for a turn the API never admitted. The proof is an HMAC of
        the entrance's nonce under the edge key, so a browser cannot forge it
        and it fits no other request.

        :param headers: raw ASGI request headers.
        :return: the hex proof, or None without one valid entrance nonce.
        """
        secret = self.secret
        if secret is None:
            return None
        nonces = [
            value for name, value in headers if name.lower() == QUOTA_NONCE
        ]
        if len(nonces) != 1 or not re.fullmatch(rb"[0-9a-f]{32}", nonces[0]):
            return None
        return hmac.new(
            secret.encode("ascii"),
            b"depositar-quota-refund:" + nonces[0],
            hashlib.sha256,
        ).hexdigest()

    @staticmethod
    def _limit(value: str, minimum: int, maximum: int):
        if re.fullmatch(r"[1-9][0-9]{0,5}", value) is None:
            raise ValueError("invalid access limit")
        number = int(value)
        if not minimum <= number <= maximum:
            raise ValueError("invalid access limit")
        return number
