"""Gate k3s releases and refreshes on the certificates they use."""

from __future__ import annotations

import base64
import re
import ssl
import subprocess
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from depositarai.operations.deployment.opensearch_tls import secret_data
from depositarai.operations.shared import openssl

# How long a certificate must still be valid. A release refuses one that ends
# sooner, so `install` has to replace it long before.
REFUSE = timedelta(days=14)
WARN = timedelta(days=30)
RENEW = timedelta(days=270)
RENEW_CA = timedelta(days=730)
_CERT_KEY = re.compile(r"\.(?:crt|cer|pem)$", re.I)
_KEY_FILE = re.compile(
    r"(?:^|[-_.])(?:private[-_.]?)?key\.(?:crt|cer|pem)$", re.I
)


class CertificateRefusalError(ValueError):
    def __init__(self, report: Mapping[str, Any]):
        super().__init__("k3s_certificate_preflight_blocked")
        self.report = report


def _pod_spec(workload: Mapping[str, Any]):
    kind = workload["kind"]
    if kind == "Pod":
        return workload["spec"]
    if kind in {"Deployment", "StatefulSet", "Job", "DaemonSet"}:
        return workload["spec"]["template"]["spec"]
    if kind == "CronJob":
        return workload["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    return None


def _sources(volume: Mapping[str, Any]):
    if "secret" in volume:
        source = volume["secret"]
        yield source["secretName"], source
    for projection in volume.get("projected", {}).get("sources", []):
        if "secret" in projection:
            source = projection["secret"]
            yield source["name"], source


def _mounts(spec: Mapping[str, Any]):
    paths = defaultdict(set)
    for group in ("initContainers", "containers", "ephemeralContainers"):
        for container in spec.get(group, []):
            for mount in container.get("volumeMounts", []):
                paths[mount["name"]].add(mount.get("subPath"))
    return paths


def _mounted_keys(source: Mapping[str, Any], paths: set[str | None]):
    if "items" not in source:
        return paths
    return {
        item["key"]
        for item in source["items"]
        if None in paths
        or any(
            item["path"] == path or item["path"].startswith(path + "/")
            for path in paths
            if path is not None
        )
    }


def _certificate_key(key: str):
    return _CERT_KEY.search(key) and not _KEY_FILE.search(key)


def _certificate_keys(source: Mapping[str, Any], paths: set[str | None]):
    return {
        key
        for key in _mounted_keys(source, paths)
        if key is None or _certificate_key(key)
    }


def references(workloads: Iterable[Mapping[str, Any]]):
    """Collect certificate keys and full-volume mounts without item lists."""
    required = defaultdict(set)
    for workload in workloads:
        spec = _pod_spec(workload)
        if spec is None:
            continue
        mounts = _mounts(spec)
        for volume in spec.get("volumes", []):
            if volume["name"] not in mounts:
                continue
            for name, source in _sources(volume):
                keys = _certificate_keys(source, mounts[volume["name"]])
                if keys:
                    required[name].update(keys)
    return required


def _row(secret: str, key: str, code: str, **fields: str):
    return {"secret": secret, "key": key, "code": code, **fields}


def _dates(certificates: Iterable[bytes], now: datetime, **source: str):
    rows = []
    for index, cert in enumerate(certificates, start=1):
        end = openssl.expiry(cert)
        left = end - now
        if left <= WARN:
            code = (
                "certificate_refused"
                if left <= REFUSE
                else "certificate_warning"
            )
            rows.append(
                dict(
                    source,
                    code=code,
                    certificate=index,
                    expires_at=end.isoformat(),
                )
            )
    return rows


def _secret_findings(
    name: str,
    keys: set[str | None],
    get_secret: Callable[[str], Mapping[str, Any]],
    now: datetime,
):
    try:
        actual, data = secret_data(get_secret(name))
        if actual != name:
            raise ValueError("k3s_tls_secret_identity")
    except (
        KeyError,
        OSError,
        TypeError,
        ValueError,
        subprocess.SubprocessError,
    ):
        return [
            _row(name, key, "secret_unavailable") for key in _sorted_keys(keys)
        ]
    scoped = {key for key in keys if key is not None}
    if None in keys:
        scoped.update(key for key in data if _certificate_key(key))
    rows = []
    for key in sorted(scoped):
        try:
            pem = base64.b64decode(data[key], validate=True)
            certs = openssl.certificates(pem, allow_other_pem=True)
            rows.extend(_dates(certs, now, secret=name, key=key))
        except (KeyError, TypeError, ValueError, OverflowError):
            rows.append(_row(name, key, "certificate_input_invalid"))
    return rows


def _sorted_keys(keys: set[str | None]):
    return sorted("*" if key is None else key for key in keys)


def _report(findings: Sequence[Mapping[str, Any]]):
    blocked = any(row["code"] != "certificate_warning" for row in findings)
    return {
        "status": "blocked" if blocked else "ready",
        "code": (
            "k3s_certificate_preflight_blocked"
            if blocked
            else "k3s_certificate_preflight_warning"
            if findings
            else "ok"
        ),
        "findings": findings,
    }


def inspect_refresh(
    ca: bytes,
    peer_certificates: Callable[[], Iterable[bytes]],
    *,
    now: datetime | None = None,
):
    """Check the configured trust bundle and the chain sent by the index."""
    now = datetime.now(timezone.utc) if now is None else now
    try:
        certs = openssl.certificates(ca, allow_other_pem=True)
        findings = _dates(certs, now, source="ca")
    except (ValueError, OverflowError):
        findings = [{"source": "ca", "code": "certificate_input_invalid"}]
    try:
        chain = peer_certificates()
    except (OSError, ValueError):
        findings.append(
            {"source": "index", "code": "certificate_chain_unavailable"}
        )
    else:
        try:
            pems = (
                ssl.DER_cert_to_PEM_cert(cert).encode("ascii")
                for cert in chain
            )
            findings.extend(_dates(pems, now, source="index"))
        except (ValueError, OverflowError):
            findings.append(
                {"source": "index", "code": "certificate_input_invalid"}
            )
    return _report(findings)


def inspect(
    workloads: Iterable[Mapping[str, Any]],
    get_secret: Callable[[str], Mapping[str, Any]],
    *,
    now: datetime | None = None,
):
    """Inspect mounted certificate keys and return metadata-only findings."""
    now = datetime.now(timezone.utc) if now is None else now
    refs = references(workloads)
    if not refs:
        return {
            "status": "blocked",
            "code": "k3s_tls_mounts_missing",
            "findings": [],
        }
    for name in refs:
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", name):
            raise ValueError("k3s_tls_reference_invalid")
    findings = [
        row
        for name, keys in sorted(refs.items())
        for row in _secret_findings(name, keys, get_secret, now)
    ]
    return _report(findings)
