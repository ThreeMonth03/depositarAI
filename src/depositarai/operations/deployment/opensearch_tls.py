"""Issue and inspect the internal k3s index certificates."""

import argparse
import base64
import json
import re
import secrets
import shutil
import sys
from collections.abc import Mapping
from ipaddress import ip_address
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.operations.shared import openssl
from depositarai.serialization import strict_json

CA_CERT = "root-ca.pem"
CA_KEY = "root-ca-key.pem"
NODE_CERT = "node.pem"
NODE_KEY = "node-key.pem"
CA_DAYS = 3650
NODE_DAYS = 365
RSA_BITS = 2048
MAX_SECRET_JSON = 2 * 1024**2


def create_ca(directory: Path):
    """Create a ten-year P-256 root in a new private directory."""
    with openssl.new_directory(directory):
        openssl.create_root(
            directory / CA_CERT,
            directory / CA_KEY,
            subject="/CN=Depositar index CA",
            days=CA_DAYS,
        )


def _check_dns(name: str):
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", name):
        raise ValueError("index_tls_dns_invalid")


def _check_loopback(address: str):
    if not ip_address(address).is_loopback:
        raise ValueError("index_tls_loopback_required")


def _extensions(dns_name: str, loopback_ip: str):
    _check_dns(dns_name)
    _check_loopback(loopback_ip)
    return (
        "basicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth,clientAuth\n"
        f"subjectAltName=DNS:{dns_name},IP:{loopback_ip}\n"
        "subjectKeyIdentifier=hash\n"
        "authorityKeyIdentifier=keyid,issuer\n"
    )


def _read_ca(ca: Path):
    with private_io.opened_directory(ca) as descriptor:
        key = private_io.read_file(
            descriptor, CA_KEY, mode=0o600, max_bytes=64 * 1024
        )
        cert = private_io.read_file(
            descriptor, CA_CERT, mode=0o600, max_bytes=openssl.CERT_LIMIT
        )
    return cert, key


def issue_node(ca: Path, directory: Path, *, dns_name: str, loopback_ip: str):
    """Issue a one-year RSA 2048 TLS server and transport peer."""
    extensions = _extensions(dns_name, loopback_ip)
    ca_cert, ca_key = _read_ca(ca)
    with openssl.new_directory(directory):
        _sign_node(ca_cert, ca_key, directory, dns_name, extensions)


def _sign_node(
    ca_cert: bytes,
    ca_key: bytes,
    directory: Path,
    dns_name: str,
    extensions: str,
):
    request = directory / "node.csr"
    config = directory / "extensions"
    issuer = directory / CA_CERT
    node = directory / NODE_CERT
    issuer.write_bytes(ca_cert)
    config.write_text(extensions, encoding="ascii")
    openssl.run(
        "req",
        "-new",
        "-newkey",
        f"rsa:{RSA_BITS}",
        "-nodes",
        "-sha256",
        "-subj",
        "/C=TW/O=depositar/OU=Search/CN=" + dns_name,
        "-keyout",
        directory / NODE_KEY,
        "-out",
        request,
    )
    openssl.run(
        "x509",
        "-req",
        "-in",
        request,
        "-CA",
        issuer,
        "-CAkey",
        "/dev/stdin",
        "-set_serial",
        "0x" + secrets.token_hex(16),
        "-sha256",
        "-days",
        str(NODE_DAYS),
        "-extfile",
        config,
        "-out",
        node,
        data=ca_key,
    )
    openssl.run(
        "verify", "-CAfile", issuer, "-verify_hostname", dns_name, node
    )
    [root] = openssl.certificates(ca_cert)
    if openssl.expiry(node.read_bytes()) > openssl.expiry(root):
        raise ValueError("index_tls_issuer_expires_before_node")
    for file in (request, config, issuer):
        file.unlink()


def read_bounded(path: Path, limit: int):
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("index_tls_input_too_large")
    return raw


def _read_root(path: Path):
    [pem] = openssl.certificates(read_bounded(path, openssl.CERT_LIMIT))
    constraints = openssl.run(
        "x509", "-noout", "-ext", "basicConstraints", data=pem
    )
    if b"CA:TRUE" not in constraints:
        raise ValueError("index_tls_expected_ca")
    openssl.run(
        "verify", "-check_ss_sig", "-CAfile", path, "/dev/stdin", data=pem
    )
    return pem


def build_bundle(old: Path, new: Path, output: Path):
    """Write the distinct old and new roots in transition order."""
    roots = [_read_root(path) for path in (old, new)]
    if (
        len({openssl.run("x509", "-outform", "DER", data=p) for p in roots})
        != 2
    ):
        raise ValueError("index_tls_duplicate_root")
    with private_io.opened_directory(output.parent) as directory:
        private_io.write_file(
            directory,
            output.name,
            b"".join(roots),
            max_bytes=openssl.CERT_LIMIT,
        )


def secret_data(secret: Mapping[str, Any]):
    """Validate the API shape before using names in operator diagnostics."""
    name = secret["metadata"]["name"]
    data = secret["data"]
    if (
        secret["kind"] != "Secret"
        or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", name)
        or type(data) is not dict
        or any(not re.fullmatch(r"[\w.-]{1,253}", k, re.ASCII) for k in data)
    ):
        raise ValueError("index_tls_invalid_secret")
    return name, data


def expiry_rows(raw: bytes, *, secret: bool):
    """Return only certificate indices, expiration times and Secret keys."""
    if not secret:
        return _expiry_rows(raw)
    name, data = secret_data(strict_json(raw))
    rows = []
    for key, value in sorted(data.items()):
        pem = base64.b64decode(value, validate=True)
        if openssl.CERT_BEGIN in pem:
            rows.extend(_expiry_rows(pem, secret=name, key=key))
    return rows


def _expiry_rows(raw: bytes, **identity: str):
    return [
        {
            **identity,
            "certificate": index,
            "expires_at": openssl.expiry(pem).isoformat(),
        }
        for index, pem in enumerate(
            openssl.certificates(raw, allow_other_pem=True), start=1
        )
    ]


def _check_new(path: Path):
    openssl.private_directory(path.parent)
    if path.exists():
        raise FileExistsError


FAILURES = (
    KeyError,
    OSError,
    TypeError,
    ValueError,
    OverflowError,
    RecursionError,
)
_PRIVATE = "folder with mode 0700, by its full path without links"
_ROOT = (_read_root, f"the {CA_CERT} of a CA")
# What each argument must be, and a check that fails if it isn't.
_ARGUMENTS = {
    "--dns-name": (_check_dns, "small letters, such as opensearch-search"),
    "--loopback-ip": (_check_loopback, "an address such as 127.0.0.1"),
    "ca": (
        _read_ca,
        f"your {_PRIVATE}, and {CA_CERT} and {CA_KEY} in it with mode 0600",
    ),
    "old": _ROOT,
    "new": _ROOT,
    "directory": (_check_new, f"a new folder in your {_PRIVATE}"),
    "output": (_check_new, f"a new file in your {_PRIVATE}"),
}


def _cause(args: argparse.Namespace, error: Exception):
    """Name the argument to correct, or else the code of the failed step."""
    code = str(error)
    if not shutil.which("openssl"):
        return "openssl isn't on your PATH"
    if args.tls_action == "expiry":
        return "input: expected PEM, or a Secret in JSON with --secret-json"
    for name, (check, expected) in _ARGUMENTS.items():
        value = getattr(args, name.strip("-").replace("-", "_"), None)
        if value is not None:
            try:
                check(value)
            except FAILURES:
                return f"{name}: expected {expected}"
    # Only our own codes: another text can hold a private value.
    own = re.fullmatch("(index_tls|local_tls|private_io)_[a-z_]+", code)
    return code if own else type(error).__name__


def command(args: argparse.Namespace):
    try:
        if args.tls_action == "create-ca":
            create_ca(args.directory)
        elif args.tls_action == "issue-node":
            issue_node(
                args.ca,
                args.directory,
                dns_name=args.dns_name,
                loopback_ip=args.loopback_ip,
            )
        elif args.tls_action == "bundle":
            build_bundle(args.old, args.new, args.output)
        else:
            raw = read_bounded(args.input, MAX_SECRET_JSON)
            print(json.dumps(expiry_rows(raw, secret=args.secret_json)))
    except FAILURES as error:
        print("index_tls_failed", file=sys.stderr)
        print(_cause(args, error), file=sys.stderr)
        return 1
    return 0
