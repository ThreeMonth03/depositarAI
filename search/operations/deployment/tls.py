"""Issue private local CAs and immutable TLS certificate generations."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import secrets
import shutil
import ssl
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
MANAGED_MARKER = "managed-tls"
PEER_PINS = "peer-pins.conf"
CERT_LIMIT = 256 * 1024
TLS_ERRORS = (OSError, ValueError, RuntimeError)
_CERTIFICATE = re.compile(
    rb"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", re.S
)


class RotationError(ValueError):
    """Report a fixed TLS rotation diagnostic."""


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


def certificate_bundle(path):
    """Return only certificate PEM blocks from a bounded public file."""
    with path.open("rb") as file:
        data = file.read(CERT_LIMIT + 1)
    certs = _CERTIFICATE.findall(data)
    if (
        len(data) > CERT_LIMIT
        or not certs
        or _CERTIFICATE.sub(b"", data).strip()
    ):
        raise RotationError("tls_certificate_invalid")
    return certs


def certificate_expiry(pem):
    end = _openssl("x509", "-noout", "-enddate", data=pem)
    seconds = ssl.cert_time_to_seconds(
        end.decode("ascii").strip().removeprefix("notAfter=")
    )
    return datetime.fromtimestamp(seconds, timezone.utc)


def _trust_set(path):
    return {
        _openssl("x509", "-outform", "DER", data=pem)
        for pem in certificate_bundle(path)
    }


def require_same_ca(current, candidate):
    if _trust_set(current) != _trust_set(candidate):
        raise RotationError("tls_ca_mismatch")


def validate_leaf(cert, key, ca, usage, *, hostname=None, now=None):
    """Require the expected trust, date, peer purpose and matching key."""
    if now is None:
        now = datetime.now(timezone.utc)
    leaf, *chain = certificate_bundle(cert)
    for pem in (leaf, *chain):
        dates = _openssl("x509", "-noout", "-startdate", data=pem)
        start = ssl.cert_time_to_seconds(
            dates.decode("ascii").strip().removeprefix("notBefore=")
        )
        if now.timestamp() < start:
            raise RotationError("tls_certificate_not_yet_valid")
        if now >= certificate_expiry(pem):
            raise RotationError("tls_certificate_expired")
    _validate_key(cert, key)
    purposes = ("sslserver", "sslclient") if usage == "peer" else (usage,)
    for purpose in purposes:
        verify_leaf_trust(cert, ca, purpose, hostname=hostname, now=now)


def _validate_key(cert, key):
    try:
        public = _openssl("x509", "-in", cert, "-noout", "-pubkey")
        key_public = _openssl(
            "pkey", "-in", key, "-passin", "pass:", "-pubout"
        )
        if public != key_public:
            raise ValueError
    except ValueError:
        raise RotationError("tls_key_mismatch") from None


def verify_leaf_trust(cert, ca, purpose, *, hostname=None, now=None):
    """Check the chain and peer purpose against an explicit trust store."""
    clock = (
        ["-no_check_time"]
        if now is None
        else ["-attime", str(int(now.timestamp()))]
    )
    args = ["-verify_hostname", hostname] if hostname else []
    try:
        _openssl(
            "verify",
            "-no-CApath",
            "-no-CAstore",
            "-CAfile",
            ca,
            "-untrusted",
            cert,
            *clock,
            "-purpose",
            purpose,
            *args,
            cert,
        )
    except ValueError:
        raise RotationError("tls_certificate_untrusted") from None


def is_managed(directory):
    return (directory / MANAGED_MARKER).is_file()


def native_mounts(directory, role):
    if is_managed(directory):
        return ((directory / role, MOUNT_ROOT),)
    return tuple(
        (directory / name, f"{MOUNT_ROOT}/{name}")
        for name in generation_files(role)
    )


def native_material_path(directory):
    return MOUNT_ROOT + "/current" if is_managed(directory) else MOUNT_ROOT


def managed_peer_pins(*serials):
    if not serials or any(
        not re.fullmatch(r"[0-9A-F]{2,40}", value) for value in serials
    ):
        raise RotationError("tls_peer_pin_invalid")
    matches = "|".join(dict.fromkeys(serials))
    return f"if ($ssl_client_serial !~ ^({matches})$) {{ return 403; }}\n"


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
            if file.is_file():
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
    parser.add_argument(
        "action", choices=("create-ca", "issue-native", "init-native")
    )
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
        elif (
            options.action == "init-native" and options.generation is not None
        ):
            from search.operations.deployment.tls_reload import (
                initialize_native,
            )

            initialize_native(options.generation, options.ca)
        else:
            parser.error("provide the seed and mount root for init-native")
    except RotationError as error:
        parser.exit(1, str(error) + "\n")
    except TLS_ERRORS:
        parser.exit(
            1, "Local TLS issuance failed. Check permissions and paths.\n"
        )


if __name__ == "__main__":
    main()
