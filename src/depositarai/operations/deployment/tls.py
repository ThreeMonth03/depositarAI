"""Issue private local CAs and immutable TLS certificate generations."""

from __future__ import annotations

import argparse
import re
import secrets
import shutil
import sys
from collections.abc import Mapping
from pathlib import Path

from depositarai.operations.shared import openssl

CA_CERT = "ca.pem"
CA_KEY = "ca.key"
NATIVE_PEERS = {
    "public-edge": "client",
    "public-entry": "peer",
    "native-gateway": "server",
}
# The host listener authenticates to public-edge with office-origin-hop.
# Both peers trust the CA mounted as office-hop-ca.pem.
ENTRY_HOP_PEERS = {"office-origin-hop": "client", "public-edge-hop": "server"}
MOUNT_ROOT = "/run/secrets/local-tls"


def create_ca(directory: Path, *, days: int = 1825):
    """Create a CA in a new directory owned by the local operator."""
    with openssl.new_directory(directory):
        openssl.create_root(
            directory / CA_CERT,
            directory / CA_KEY,
            subject="/CN=Depositar local CA",
            days=days,
        )


def _issue(ca: Path, directory: Path, name: str, usage: str, days: int):
    key, cert = directory / (name + ".key"), directory / (name + ".pem")
    request, extensions = directory / "request.csr", directory / "extensions"
    usages = {
        "server": "serverAuth",
        "client": "clientAuth",
        "peer": "serverAuth,clientAuth",
    }
    extensions.write_text(
        "basicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature\n"
        f"extendedKeyUsage={usages[usage]}\n"
        f"subjectAltName=DNS:{name}\n",
        encoding="ascii",
    )
    openssl.run(
        "req",
        "-new",
        "-newkey",
        "ec",
        "-pkeyopt",
        "ec_paramgen_curve:prime256v1",
        "-nodes",
        "-sha256",
        "-subj",
        "/CN=" + name,
        "-keyout",
        key,
        "-out",
        request,
    )
    openssl.run(
        "x509",
        "-req",
        "-in",
        request,
        "-CA",
        ca / CA_CERT,
        "-CAkey",
        ca / CA_KEY,
        "-set_serial",
        "0x" + secrets.token_hex(16),
        "-sha256",
        "-days",
        str(days),
        "-extfile",
        extensions,
        "-out",
        cert,
    )
    root, *_ = openssl.certificates((ca / CA_CERT).read_bytes())
    if openssl.expiry(cert.read_bytes()) > openssl.expiry(root):
        raise ValueError("local_tls_issuer_expires_before_peer")
    request.unlink()
    extensions.unlink()


def issue_generation(
    ca: Path, directory: Path, peers: Mapping[str, str], *, days: int = 90
):
    """Issue named DNS peers in a new directory and retain prior generations.

    Map each DNS name to server, client or peer (both extended key usages).
    The CA private key stays in its own directory during issuance and rotation.
    """
    openssl.private_directory(ca)
    if not peers or any(
        not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,62}", name)
        or name == "ca"
        or usage not in {"server", "client", "peer"}
        for name, usage in peers.items()
    ):
        raise ValueError("local_tls_peer_invalid")
    with openssl.new_directory(directory):
        shutil.copyfile(ca / CA_CERT, directory / CA_CERT)
        for name, usage in peers.items():
            _issue(ca, directory, name, usage, days)


def certificate_serial(path: Path | str):
    """Return the serial in the format used by nginx ssl_client_serial."""
    response = openssl.run("x509", "-in", path, "-noout", "-serial").strip()
    serial = response.removeprefix(b"serial=")
    if not re.fullmatch(rb"[0-9A-F]{2,40}", serial):
        raise ValueError("local_tls_serial_invalid")
    return serial.decode("ascii")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    generations = {
        "issue-native": NATIVE_PEERS,
        "issue-front-machine-hop": ENTRY_HOP_PEERS,
    }
    parser.add_argument("action", choices=("create-ca", *generations))
    parser.add_argument("ca", type=Path)
    parser.add_argument("generation", type=Path, nargs="?")
    # Remove after 2027-03-31: older runbooks call issue-office-hop.
    if sys.argv[1:2] == ["issue-office-hop"]:
        sys.argv[1] = "issue-front-machine-hop"
    options = parser.parse_args()
    try:
        if options.action == "create-ca" and options.generation is None:
            create_ca(options.ca)
        elif options.action in generations and options.generation is not None:
            issue_generation(
                options.ca, options.generation, generations[options.action]
            )
        else:
            parser.error("provide a generation directory when issuing leaves")
    except (OSError, ValueError, RuntimeError):
        parser.exit(
            1,
            "Local TLS issuance failed. Check the paths, their permissions, "
            "and that the CA ends after the new certificates.\n",
        )


if __name__ == "__main__":
    main()
