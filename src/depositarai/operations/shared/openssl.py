"""Private OpenSSL execution and PEM certificate parsing."""

from __future__ import annotations

import os
import re
import shutil
import ssl
import subprocess
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from depositarai import private_io

CERT_LIMIT = 256 * 1024
CERT_BEGIN = b"-----BEGIN CERTIFICATE-----"
_CERTIFICATE = re.compile(
    CERT_BEGIN + rb"[\r\nA-Za-z0-9+/=]+-----END CERTIFICATE-----"
)


def run(
    *arguments: str | os.PathLike[str], data: bytes | None = None
) -> bytes:
    try:
        result = subprocess.run(
            ["openssl", *arguments],
            check=True,
            stdin=subprocess.DEVNULL if data is None else None,
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        raise ValueError("local_tls_openssl_failed") from None
    return result.stdout


def private_directory(path: Path):
    os.close(private_io.open_directory(path))


@contextmanager
def new_directory(path: Path):
    """Reserve a private generation and remove partial issuance on failure."""
    private_directory(path.parent)
    path.mkdir(mode=0o700)
    try:
        yield
        for file in path.iterdir():
            file.chmod(0o600)
    except BaseException:
        shutil.rmtree(path)
        raise


def create_root(certificate: Path, key: Path, *, subject: str, days: int):
    """Create a P-256 root that can't sign another CA."""
    run(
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
        subject,
        "-addext",
        "basicConstraints=critical,CA:TRUE,pathlen:0",
        "-addext",
        "keyUsage=critical,keyCertSign,cRLSign",
        "-keyout",
        key,
        "-out",
        certificate,
    )


def certificates(raw: bytes, *, allow_other_pem: bool = False):
    """Read every PEM certificate in order and reject incomplete bundles."""
    if len(raw) > CERT_LIMIT:
        raise ValueError("tls_certificate_invalid")
    certs = _CERTIFICATE.findall(raw)
    if (
        not certs
        or len(certs) != raw.count(CERT_BEGIN)
        or not allow_other_pem
        and _CERTIFICATE.sub(b"", raw).strip()
    ):
        raise ValueError("tls_certificate_invalid")
    return [pem + b"\n" for pem in certs]


def expiry(pem: bytes):
    """Return one certificate's notAfter timestamp in UTC."""
    end = run("x509", "-noout", "-enddate", data=pem)
    seconds = ssl.cert_time_to_seconds(
        end.decode("ascii").strip().removeprefix("notAfter=")
    )
    return datetime.fromtimestamp(seconds, timezone.utc)
