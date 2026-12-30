"""Export certificate expiry and the readiness of the search workloads."""

import json
import os
import re
import socket
import ssl
import subprocess
import time
from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import partial
from hashlib import sha256
from http.client import HTTPException, HTTPSConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

IDENTITY = Path("/var/run/product-health")
WORKLOADS = {
    "opensearch-search": "statefulsets",
    "conversation-api": "deployments",
}
RERANKERS = {"reranker", "reranker-2"}
PEM = re.compile(
    rb"-----BEGIN CERTIFICATE-----\s+([a-zA-Z0-9+/=\s]+?)"
    rb"-----END CERTIFICATE-----"
)
ERRORS = (OSError, ValueError, HTTPException, subprocess.SubprocessError)


def metric(series, value, **labels):
    def escape(text):
        return (
            text.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')
        )

    selector = ",".join(
        f'{key}="{escape(val)}"' for key, val in labels.items()
    )
    return f"depositar_{series}{{{selector}}} {value}\n"


def certificate(der, **labels):
    result = subprocess.run(
        [
            "/usr/bin/openssl",
            "x509",
            "-inform",
            "DER",
            "-noout",
            "-enddate",
            "-subject",
            "-nameopt",
            "sep_multiline,utf8",
        ],
        input=der,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=3,
    )
    lines = result.stdout.decode("utf-8").splitlines()
    expiry = ssl.cert_time_to_seconds(lines[0].removeprefix("notAfter="))
    common_name = next(
        (
            line.strip().partition("=")[2]
            for line in lines[1:]
            if line.strip().startswith("CN=")
        ),
        "",
    )
    return metric(
        "certificate_expiry_timestamp_seconds",
        expiry,
        **labels,
        subject_cn=common_name,
        fingerprint=sha256(der).hexdigest(),
    )


class Kubernetes:
    def __init__(self, namespace):
        self.namespace = namespace
        self.context = ssl.create_default_context(
            cafile=str(IDENTITY / "ca.crt")
        )

    def get(self, api, resource, name=None):
        path = f"{api}/namespaces/{self.namespace}/{resource}"
        if name is not None:
            path += f"/{name}"
        # Read the projected token per request so kubelet rotations apply.
        token = (IDENTITY / "token").read_text().strip()
        with closing(
            HTTPSConnection(
                os.environ["KUBERNETES_SERVICE_HOST"],
                int(os.environ["KUBERNETES_SERVICE_PORT"]),
                timeout=3,
                context=self.context,
            )
        ) as connection:
            connection.request(
                "GET", path, headers={"Authorization": f"Bearer {token}"}
            )
            response = connection.getresponse()
            if response.status == 404:
                return None
            if response.status != 200:
                raise OSError("Kubernetes read failed")
            limit = 2 * 1024 * 1024
            raw = response.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("Kubernetes response exceeds the read limit")
        return json.loads(raw)


def secret_certificates(client, name):
    secret = client.get("/api/v1", "secrets", name)
    if secret is None:
        raise OSError("Secret missing")
    for key, value in secret.get("data", {}).items():
        for payload in PEM.findall(b64decode(value, validate=True)):
            yield certificate(
                b64decode(b"".join(payload.split()), validate=True),
                secret=name,
                key=key,
            )


def edge_certificates(target):
    # Measure the chain even after expiry. This handshake sends no credentials
    # or application data and is limited to the configured address and port.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    with (
        socket.create_connection(
            (target["address"], target["port"]), 3
        ) as raw,
        context.wrap_socket(raw, server_hostname=target["serverName"]) as tls,
    ):
        chain = tls.get_unverified_chain()
    if not chain:
        raise ValueError("Edge did not return a TLS certificate")
    for der in chain:
        yield certificate(der, edge=target["name"])


def certificate_samples(source, name, read):
    samples = set()
    try:
        for sample in read():
            samples.add(sample)
        success = int(bool(samples))
    except ERRORS:
        success = 0
    return "".join(sorted(samples)) + metric(
        "certificate_source_up", success, source=source, name=name
    )


def routed_api(client):
    service = client.get("/api/v1", "services", "conversation-api") or {}
    selector = service.get("spec", {}).get("selector")
    if not selector:
        return None
    deployments = client.get("/apis/apps/v1", "deployments") or {}
    matching = [
        item
        for item in deployments.get("items", [])
        if selector.items()
        <= item["spec"]["template"]
        .get("metadata", {})
        .get("labels", {})
        .items()
    ]
    return matching[0] if len(matching) == 1 else None


def workload_sample(client, name, resource):
    try:
        workload = (
            routed_api(client)
            if name == "conversation-api"
            else client.get("/apis/apps/v1", resource, name)
        )
    except ERRORS:
        workload = None
    return ready_sample(name, workload)


def reranker_samples(client):
    """Report each copy that the site has. A site may have none."""
    try:
        deployments = client.get("/apis/apps/v1", "deployments") or {}
    except ERRORS:
        return ""  # Then conversation-api has a sample with 0.
    return "".join(
        ready_sample(name, item)
        for item in deployments.get("items", [])
        if (name := item["metadata"]["name"]) in RERANKERS
    )


def ready_sample(name, workload):
    ready = False
    if workload is not None:
        status = workload.get("status", {})
        expected = workload["spec"].get("replicas", 1)
        ready = expected > 0 and status.get("readyReplicas", 0) >= max(
            expected, status.get("replicas", 0)
        )
    return metric("search_workload_ready", int(ready), workload=name)


class Snapshot:
    def __init__(self):
        self.latest = (0.0, b"")

    def refresh(self, config):
        client = Kubernetes(config["namespace"])
        readers = [
            partial(workload_sample, client, name, resource)
            for name, resource in WORKLOADS.items()
        ]
        readers.append(partial(reranker_samples, client))
        readers.extend(
            partial(
                certificate_samples,
                "secret",
                name,
                partial(secret_certificates, client, name),
            )
            for name in config["secretNames"]
        )
        readers.extend(
            partial(
                certificate_samples,
                "edge",
                target["name"],
                partial(edge_certificates, target),
            )
            for target in config["edgeTargets"]
        )
        with ThreadPoolExecutor(max_workers=8) as pool:
            while True:
                pending = [pool.submit(read) for read in readers]
                samples = "".join(future.result() for future in pending)
                self.latest = time.monotonic(), samples.encode()
                time.sleep(15)

    def current(self):
        measured, samples = self.latest
        if samples and time.monotonic() - measured < 90:
            return samples
        return b""


class MetricsHandler(BaseHTTPRequestHandler):
    def __init__(self, snapshot, *args):
        self.snapshot = snapshot
        super().__init__(*args)

    def do_GET(self):
        if self.path != "/metrics":
            self.send_error(404)
            return
        samples = self.snapshot.current()
        if not samples:
            self.send_error(503)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(samples)))
        self.end_headers()
        self.wfile.write(samples)

    def log_message(self, format, *args):
        # Never log API payloads, certificate bodies or request headers.
        return


def main():
    config = json.loads(Path("/etc/product-health/sources.json").read_bytes())
    snapshot = Snapshot()
    Thread(target=snapshot.refresh, args=(config,), daemon=True).start()
    with HTTPServer(("", 9809), partial(MetricsHandler, snapshot)) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
