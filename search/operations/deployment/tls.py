"""Issue private local CAs and immutable TLS certificate generations."""

import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess

from search.operations.shared import private_io


CA_CERT = "ca.pem"
CA_KEY = "ca.key"
NATIVE_PEERS = {
    "public-edge": "client",
    "public-entry": "peer",
    "native-gateway": "server",
}
MOUNT_ROOT = "/run/secrets/local-tls"


def generation_files(*peers):
    return (CA_CERT,) + tuple(
        name + suffix for name in peers for suffix in (".pem", ".key")
    )


def _openssl(*arguments, data=None):
    try:
        result = subprocess.run(
            ["openssl", *arguments],
            check=True,
            **(
                {"stdin": subprocess.DEVNULL}
                if data is None
                else {"input": data}
            ),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        raise ValueError("local_tls_openssl_failed") from None
    return result.stdout


def _private_directory(path):
    descriptor = private_io.open_directory(path)
    os.close(descriptor)


@contextmanager
def _new_directory(path):
    _private_directory(path.parent)
    # Reserve the generation exclusively. A failed issuance removes only
    # this directory, and callers publish configuration after it returns.
    path.mkdir(mode=0o700)
    try:
        yield
        for file in path.iterdir():
            file.chmod(0o600)
    except BaseException:
        shutil.rmtree(path)
        raise


def create_ca(directory, *, days=1825):
    """Create a CA in a new directory owned by the local operator."""
    with _new_directory(directory):
        _openssl(
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-nodes",
            "-sha256",
            "-days",
            str(days),
            "-subj",
            "/CN=Depositar local CA",
            "-addext",
            "basicConstraints=critical,CA:TRUE,pathlen:0",
            "-addext",
            "keyUsage=critical,keyCertSign,cRLSign",
            "-keyout",
            directory / CA_KEY,
            "-out",
            directory / CA_CERT,
        )


def _issue(ca, directory, name, usage, days):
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
    _openssl(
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
    _openssl(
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
    request.unlink()
    extensions.unlink()


def issue_generation(ca, directory, peers, *, days=90):
    """Issue named DNS peers in a new directory and retain prior generations.

    Map each DNS name to server, client or peer (both extended key usages).
    The CA private key stays in its own directory during issuance and rotation.
    """
    _private_directory(ca)
    if not peers or any(
        not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,62}", name)
        or name == "ca"
        or usage not in {"server", "client", "peer"}
        for name, usage in peers.items()
    ):
        raise ValueError("local_tls_peer_invalid")
    with _new_directory(directory):
        shutil.copyfile(ca / CA_CERT, directory / CA_CERT)
        for name, usage in peers.items():
            _issue(ca, directory, name, usage, days)


def certificate_serial(path):
    """Return the serial in the format used by nginx ssl_client_serial."""
    response = _openssl("x509", "-in", path, "-noout", "-serial").strip()
    serial = response.removeprefix(b"serial=")
    if not re.fullmatch(rb"[0-9A-F]{2,40}", serial):
        raise ValueError("local_tls_serial_invalid")
    return serial.decode("ascii")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("create-ca", "issue-native"))
    parser.add_argument("ca", type=Path)
    parser.add_argument("generation", type=Path, nargs="?")
    options = parser.parse_args()
    try:
        if options.action == "create-ca" and options.generation is None:
            create_ca(options.ca)
        elif (
            options.action == "issue-native" and options.generation is not None
        ):
            issue_generation(options.ca, options.generation, NATIVE_PEERS)
        else:
            parser.error("provide a generation directory for issue-native")
    except (OSError, ValueError, RuntimeError):
        parser.exit(
            1, "Local TLS issuance failed. Check permissions and paths.\n"
        )


if __name__ == "__main__":
    main()
