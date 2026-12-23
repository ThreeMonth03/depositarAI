"""Find private coordinates in contribution text without echoing matches."""

from __future__ import annotations

import codecs
import re
import subprocess
from collections.abc import Iterable, Iterator
from hashlib import sha256
from ipaddress import IPv4Address, IPv6Address, ip_network
from pathlib import Path

from depositarai.operations.shared.paths import repository_root
from depositarai.serialization import strict_json

PRIVATE_NETWORKS = tuple(
    ip_network(network)
    for network in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",
        "169.254.0.0/16",
    )
)
IPV6_LOOPBACK = IPv6Address("::1")
EXAMPLE_DOMAINS = ("example.com", "example.org", "example.net")
EXAMPLE_SUFFIXES = (
    ".test",
    ".example",
    ".example.com",
    ".example.org",
    ".example.net",
)
# The public endpoints documented by this project use HTTP and HTTPS.
WEB_PORTS = {80, 443}

FLAGS = re.IGNORECASE | re.ASCII
IPV4 = re.compile(r"(?<![\w.])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?!\w|\.\w)", FLAGS)
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
HOSTNAME = rf"{LABEL}(?:\.{LABEL})*"
EMAIL_DOMAIN = rf"(?:{LABEL}\.)+[a-z](?:[a-z0-9-]{{0,61}}[a-z0-9])?"
LOCAL_PART = r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]"
EMAIL = re.compile(
    rf"(?<!{LOCAL_PART})({LOCAL_PART}{{1,64}})@({EMAIL_DOMAIN})"
    r"(?![\w-]|\.[\w-])",
    FLAGS,
)
HOST_PORT = re.compile(
    r"(?<![\w.\-:\[])"
    # Exclude ISO timestamps that resemble a single-label hostname and port.
    r"(?!(?:[0-9]{4}-[0-9]{2}-[0-9]{2})?T[0-9]{2}:[0-9]{2}:)"
    rf"({HOSTNAME}\.?|\[[a-f0-9:.]+\]):"
    r"([0-9]{1,5})(?!\w|\.[0-9])",
    FLAGS,
)
# An unqualified Docker Hub image has a tag after the colon. Registry
# names and ports are excluded by the single-component repository pattern.
DOCKER_HUB_FROM = re.compile(
    r"FROM [a-z0-9][a-z0-9_-]*:[\w][\w.-]*@sha256:[0-9a-f]{64}"
    r" AS [a-z0-9][a-z0-9_.-]*",
    FLAGS,
)
NUMERIC_HOST = re.compile(r"[0-9.]+")
OBJECT_ID = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
REVIEWABLE = {"private_ipv4", "email", "host_port"}
HUNK = re.compile(rb"@@ -[0-9]+(?:,[0-9]+)? \+([0-9]+)(?:,[0-9]+)? @@")

REVIEWED_PATH = (
    repository_root() / ".github/security/public-text-reviewed.json"
)
Reviewed = set[tuple[str, str, str]]


def _example_domain(host: str) -> bool:
    host = host.lower().removesuffix(".")
    return host in EXAMPLE_DOMAINS or host.endswith(EXAMPLE_SUFFIXES)


def _private_ipv4(line: str) -> bool:
    for match in IPV4.finditer(line):
        try:
            address = IPv4Address(match[0])
        except ValueError:
            continue
        if any(address in network for network in PRIVATE_NETWORKS):
            return True
    return False


def _unapproved_email(line: str) -> bool:
    for match in EMAIL.finditer(line):
        local, host = match[1].lower(), match[2].lower()
        if (
            _example_domain(host)
            or host == "users.noreply.github.com"
            or (local == "noreply" and host == "anthropic.com")
        ):
            continue
        return True
    return False


def _reviewable_host(host: str) -> bool:
    host = host.removesuffix(".")
    try:
        if host.startswith("["):
            return IPv6Address(host[1:-1]) != IPV6_LOOPBACK
        if NUMERIC_HOST.fullmatch(host):
            return not IPv4Address(host).is_loopback
    except ValueError:
        return False
    return host.lower() != "localhost"


def _nonstandard_host_port(line: str) -> bool:
    for match in HOST_PORT.finditer(line):
        host, port = match[1], int(match[2])
        if (
            port <= 65535
            and port not in WEB_PORTS
            and not _example_domain(host)
            and _reviewable_host(host)
        ):
            return True
    return False


def categories(
    line: str, deny_literals: tuple[str, ...] = ()
) -> Iterator[str]:
    """Yield each matching category once for a source or body line."""
    if _private_ipv4(line):
        yield "private_ipv4"
    if _unapproved_email(line):
        yield "email"
    if _nonstandard_host_port(line):
        yield "host_port"
    if deny_literals:
        folded = line.casefold()
        if any(value in folded for value in deny_literals):
            yield "deny_list"


def _safe_source(source: str, deny_literals: tuple[str, ...]) -> str:
    return (
        "<redacted path>" if any(categories(source, deny_literals)) else source
    )


def body_issues(
    body: str,
    deny_literals: tuple[str, ...] = (),
    *,
    source: str | None = None,
) -> list[str]:
    """Report public-text findings using one-based lines in the raw body."""
    location = _safe_source(source, deny_literals) + ":" if source else "line "
    return [
        f"public_text_{category} at {location}{number}"
        for number, line in enumerate(body.splitlines(), 1)
        for category in categories(line, deny_literals)
    ]


def line_digest(line: str) -> str:
    return sha256(line.encode("utf-8", errors="surrogateescape")).hexdigest()


def load_reviewed(path: Path = REVIEWED_PATH) -> Reviewed:
    """Load exceptions bound to a path, category and exact source line."""
    return reviewed_lines(strict_json(path.read_bytes()))


def reviewed_lines(by_reason: dict) -> Reviewed:
    """Validate the reviewed lines, which the list groups by reason."""
    if not all(reason.strip() for reason in by_reason):
        raise ValueError
    rows = [
        (source, category, digests)
        for paths in by_reason.values()
        for source, categories in paths.items()
        for category, digests in categories.items()
    ]
    for _, category, digests in rows:
        if category not in REVIEWABLE or not all(
            DIGEST.fullmatch(digest) for digest in digests
        ):
            raise ValueError
    return {
        (source, category, digest)
        for source, category, digests in rows
        for digest in digests
    }


def _added_lines(patch: Iterable[bytes]) -> Iterator[tuple[str, int, str]]:
    """Decode a zero-context Git patch into destination lines."""
    path, number = None, None
    for line in patch:
        if line.startswith(b"diff --git "):
            path, number = None, None
        elif path is None and line.startswith(b"+++ "):
            name = line[4:].removesuffix(b"\n").removesuffix(b"\t")
            if name.startswith(b'"') and name.endswith(b'"'):
                name = codecs.escape_decode(name[1:-1])[0]
            if not name.startswith(b"b/"):
                raise ValueError
            path = name[2:].decode("utf-8", errors="surrogateescape")
        elif match := HUNK.match(line):
            number = int(match[1])
        elif path is not None and number is not None:
            if line.startswith(b"+"):
                text = line[1:].removesuffix(b"\n").removesuffix(b"\r")
                decoded = text.decode("utf-8", errors="surrogateescape")
                yield path, number, decoded
            if line.startswith((b"+", b" ")):
                number += 1


def _commit_id(revision: str) -> str:
    result = subprocess.run(
        [
            "git",
            "rev-parse",
            "--verify",
            "--end-of-options",
            f"{revision}^{{commit}}",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    commit = result.stdout.decode("ascii").strip()
    if result.returncode or not OBJECT_ID.fullmatch(commit):
        raise ValueError
    return commit


def diff_issues(
    base: str,
    head: str,
    reviewed: Reviewed,
    deny_literals: tuple[str, ...] = (),
) -> list[str]:
    """Report public-text findings from the merge base to the head commit."""
    diff_range = f"{_commit_id(base)}...{_commit_id(head)}"
    command = [
        "git",
        "-c",
        "core.quotePath=true",
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
        "--find-renames",
        "--unified=0",
        "--diff-filter=AMRT",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        diff_range,
        "--",
    ]
    with subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as git:
        assert git.stdout is not None
        findings = list(
            added_line_issues(
                _added_lines(git.stdout), reviewed, deny_literals
            )
        )
        if git.wait():
            raise ValueError
    return findings


def added_line_issues(
    lines: Iterable[tuple[str, int, str]],
    reviewed: Reviewed,
    deny_literals: tuple[str, ...] = (),
) -> Iterator[str]:
    """Apply exceptions only to matching paths, categories and lines."""
    for path, number, line in lines:
        for category in categories(line, deny_literals):
            if (
                category == "host_port"
                and Path(path).name == "Dockerfile"
                and DOCKER_HUB_FROM.fullmatch(line)
            ):
                continue
            if (path, category, line_digest(line)) in reviewed:
                continue
            location = _safe_source(path, deny_literals)
            yield f"public_text_{category} at {location}:{number}"
