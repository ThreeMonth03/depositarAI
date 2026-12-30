"""Read and change the running site through the Kubernetes API."""

import base64
import json
import math
import re
import stat
import subprocess
import time
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from http.client import HTTPException
from ipaddress import IPv4Address
from pathlib import Path
from typing import Any
from uuid import uuid4

from depositarai import eligibility
from depositarai.operations.deployment.certificate_check import WARN
from depositarai.operations.deployment.refresh import status
from depositarai.operations.deployment.refresh.record import (
    API,
    NAMESPACE,
    SLOT,
    SWITCH,
    api_name,
)
from depositarai.operations.deployment.release.commands import kubectl_wait
from depositarai.operations.deployment.release.verify import (
    read_routed_version,
    version_matches,
)
from depositarai.operations.shared import openssl
from depositarai.secrets import SERVICE_KEY, one_line, read_secret
from depositarai.serialization import compact_json, strict_json
from depositarai.transport.http import HTTPRequest, UrllibTransport
from depositarai.transport.version import verify_ready

READINESS_RETRY_DELAY = 3

# Let kubectl select the current user and resolve paths relative to the
# kubeconfig. Keep the selected credential in the private pipe, never in
# arguments, diagnostics or the public refresh record.
_CLIENT = (
    "go-template={{with (index .users 0).user}}"
    '{{if index . "client-certificate-data"}}'
    '{{index . "client-certificate-data"}}'
    "{{else if .token}}token:{{.token}}"
    "{{else if .tokenFile}}tokenFile:{{.tokenFile}}{{end}}{{end}}"
)


def _kubectl(config: Mapping[str, Any]):
    return [
        "kubectl",
        "--kubeconfig",
        config["kubeconfig"],
        "--namespace",
        NAMESPACE,
    ]


def _token_end(token: bytes):
    """Read the claimed date for monitoring only, without authenticating."""
    if not re.fullmatch(rb"[\w-]+\.[\w-]+\.[\w-]+", token):
        raise ValueError
    payload = token.split(b".")[1]
    claims = strict_json(
        base64.b64decode(payload + b"=" * (-len(payload) % 4), b"-_", True)
    )
    if not isinstance(claims, dict) or type(claims.get("exp")) is not int:
        raise ValueError
    return datetime.fromtimestamp(claims["exp"], timezone.utc)


def _token(path: Path):
    """Return the token, and what to report until it is about to end."""
    mode = path.lstat().st_mode
    if stat.S_ISREG(mode) and mode & 0o077:
        # Its date still matters: an open file mode is only a warning.
        with path.open("rb") as stream:
            return one_line(stream.read(4097), SERVICE_KEY), status.TOKEN_MODE
    return read_secret(path, SERVICE_KEY, range(1, 4097)), "ok"


def _credential_end(view: bytes, kubeconfig: Path):
    """Return the end, the code near it and the code until then."""
    fine = "ok"
    if view.startswith(b"tokenFile:"):
        name = view.removeprefix(b"tokenFile:").decode()
        token, fine = _token(kubeconfig.parent / name)
        view = b"token:" + token.encode("ascii")
    if view.startswith(b"token:"):
        try:
            end = _token_end(view.removeprefix(b"token:"))
        except (ValueError, OSError, OverflowError, RecursionError):
            return None, "", status.TOKEN if fine == "ok" else fine
        return end, status.TOKEN_EXPIRING, fine
    pem = base64.b64decode(view, validate=True)
    end = openssl.expiry(openssl.certificates(pem)[0])
    return end, status.EXPIRING, fine


def inspect_kubeconfig(config: Mapping[str, Any]):
    """Report the client's remaining days without contacting the cluster."""
    try:
        view = subprocess.run(
            [
                *_kubectl(config),
                "config",
                "view",
                "--minify",
                "--flatten",
                "--raw",
                "-o",
                _CLIENT,
            ],
            capture_output=True,
            check=True,
            timeout=10,
        )
        end, ending, fine = _credential_end(
            view.stdout, Path(config["kubeconfig"])
        )
        if end is None:
            return {"code": fine}
        left = end - datetime.now(timezone.utc)
    except (
        OSError,
        ValueError,
        TypeError,
        OverflowError,
        subprocess.SubprocessError,
    ):
        return {"code": status.UNAVAILABLE}
    return {
        "code": ending if left <= WARN else fine,
        "days_left": max(0, math.ceil(left.total_seconds() / 86400)),
    }


class APIStatusError(ValueError):
    def __init__(self, status: int):
        super().__init__("k3s_refresh_api_status")
        self.http_status = status


def check(condition: object):
    if not condition:
        raise ValueError("k3s_refresh_verification_failed")


def withdrawal_list(spec: Mapping[str, Any]):
    """Identify the list mounted for every search by this API."""
    pod = spec["template"]["spec"]
    [api] = pod["containers"]
    [mount] = [
        item for item in api["volumeMounts"] if item["name"] == "eligibility"
    ]
    check(
        mount["mountPath"] == str(eligibility.CONTAINER_ROOT)
        and mount.get("readOnly") is True
        and not (mount.keys() & {"subPath", "subPathExpr"})
    )
    [volume] = [
        item for item in pod["volumes"] if item["name"] == "eligibility"
    ]
    return volume["configMap"]["name"]


def check_withdrawals(active: Mapping[str, Any], target: Mapping[str, Any]):
    """Require both deployments to mount the same withdrawal list."""
    check(withdrawal_list(target) == withdrawal_list(active))


def remaining(deadline: float, limit: float):
    seconds = min(deadline - time.monotonic(), limit)
    if seconds <= 0:
        raise TimeoutError("k3s_refresh_deadline")
    return seconds


def version_fields(release: Mapping[str, Any]):
    return {
        "revision": release["revision"],
        "catalog_manifest_sha256": release["manifest"],
    }


def guarded_patch(
    meta: Mapping[str, Any], changes: list[dict[str, Any]], *, fence: bool
):
    """Test the exact object and invalidate queued patches even on a no-op."""
    patch = [
        {"op": "test", "path": "/metadata/" + field, "value": meta[field]}
        for field in ("uid", "resourceVersion")
    ]
    patch.extend(changes)
    if fence:
        annotations = dict(meta.get("annotations", {}))
        annotations[SWITCH] = uuid4().hex
        patch.append(
            {
                "op": "add",
                "path": "/metadata/annotations",
                "value": annotations,
            }
        )
    return patch


def _api_request(
    peer: str,
    path: str,
    key: str,
    deadline: float,
    body: bytes | None = None,
):
    origin = f"http://{IPv4Address(peer)}:8000"
    headers = (
        ("Content-Type", "application/json"),
        ("Authorization", "Bearer " + key),
    )
    url = origin + path
    response = UrllibTransport().send(
        HTTPRequest("GET" if body is None else "POST", url, headers, body),
        timeout=remaining(deadline, 30 if body is None else 125),
        max_bytes=2 * 1024**2,
    )
    check(response.url == url)
    if response.status != 200:
        raise APIStatusError(response.status)
    return strict_json(response.body)


class Cluster:
    def __init__(self, config: Mapping[str, Any], deadline: float):
        self.prefix = _kubectl(config)
        self.key = read_secret(Path(config["api_key"]))
        self.deadline = deadline

    def call(
        self,
        *args: str,
        body: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
        timeout: float = 35,
        kubectl_timeout_margin: int | None = None,
    ):
        command = self.prefix + list(args)
        seconds = remaining(self.deadline, timeout)
        if kubectl_timeout_margin is not None:
            try:
                wait, seconds = kubectl_wait(seconds, kubectl_timeout_margin)
            except TimeoutError:
                raise TimeoutError("k3s_refresh_deadline") from None
            command.append(wait)
        try:
            run = subprocess.run(
                command,
                input=None
                if body is None
                else json.dumps(body).encode("utf-8"),
                capture_output=True,
                timeout=seconds,
                check=True,
            )
        except (OSError, subprocess.SubprocessError) as error:
            if args[:2] == ("rollout", "status"):
                vars(error)["kubectl_subcommand"] = "rollout status"
            elif args and args[0] in {"create", "delete", "get", "patch"}:
                vars(error)["kubectl_subcommand"] = args[0]
            raise
        if args[-2:] != ("-o", "json"):
            return None
        if "--ignore-not-found" in args and not run.stdout.strip():
            return None
        return strict_json(run.stdout)

    def get(self, kind: str, *args: str, timeout: float = 35) -> dict:
        value = self.call("get", kind, *args, "-o", "json", timeout=timeout)
        if not isinstance(value, dict):
            raise ValueError("k3s_refresh_resource_response_invalid")
        return value

    def service(self, uid: str, *, timeout: float = 35):
        service = self.get("service", API, timeout=timeout)
        check(service["metadata"]["uid"] == uid)
        return service

    def endpoints(self, service: str):
        slices = self.get(
            "endpointslices", "-l", "kubernetes.io/service-name=" + service
        )["items"]
        return [
            (endpoint["targetRef"]["uid"], str(IPv4Address(address)))
            for item in slices
            for endpoint in item["endpoints"]
            if endpoint["conditions"]["ready"] is True
            and not endpoint["conditions"].get("terminating")
            for address in endpoint["addresses"]
        ]

    def peer(self, service: str):
        [(_uid, peer)] = self.endpoints(service)
        return peer

    def probe(
        self, peer: str, release: Mapping[str, Any], *, retry: bool = True
    ):
        while True:
            check(version_matches(self.version(peer), version_fields(release)))
            try:
                ready = self.api_get(peer, "/readyz")
            except (APIStatusError, TimeoutError) as error:
                if not retry or (
                    isinstance(error, APIStatusError)
                    and error.http_status != 503
                ):
                    raise
                time.sleep(remaining(self.deadline, READINESS_RETRY_DELAY))
            else:
                self.verify_ready(ready, release)
                remaining(self.deadline, 1)
                return

    def version(self, peer: str):
        return self.api_get(peer, "/v1/version")

    def api_get(self, peer: str, path: str):
        return _api_request(peer, path, self.key, self.deadline)

    def explain_search(self, payload: Mapping[str, Any]):
        service = self.get("service", API)
        return _api_request(
            service["spec"]["clusterIP"],
            "/v1/explain-search",
            self.key,
            self.deadline,
            compact_json(payload),
        )

    def target(self, release: Mapping[str, Any]):
        items = self.pods(release["slot"])
        pods = [
            pod
            for pod in items
            if not pod["metadata"].get("deletionTimestamp")
        ]
        check(len(pods) == 1)
        pod = pods[0]
        check(
            any(
                c["type"] == "Ready" and c["status"] == "True"
                for c in pod["status"]["conditions"]
            )
        )
        return pod["metadata"]["uid"], pod["status"]["podIP"]

    def pods(self, slot: str):
        return self.get("pods", "-l", f"{SLOT}={slot}")["items"]

    def verify_route(self, release: Mapping[str, Any], uid: str):
        target = self.target(release)
        while True:
            service = self.service(uid)
            check(service["spec"]["selector"][SLOT] == release["slot"])
            if self.endpoints(API) == [target]:
                try:
                    # Recheck the selector and endpoints on each routed try.
                    self.probe_routed(service["spec"]["clusterIP"], release)
                except (HTTPException, OSError, ValueError):
                    pass
                else:
                    service = self.service(uid)
                    check(service["spec"]["selector"][SLOT] == release["slot"])
                    remaining(self.deadline, 1)
                    return
            time.sleep(remaining(self.deadline, 0.5))

    def probe_routed(self, address: str, release: Mapping[str, Any]):
        peer = str(IPv4Address(address))
        version = read_routed_version(
            peer, self.key, remaining(self.deadline, 30)
        )
        check(version_matches(version, version_fields(release)))
        self.verify_ready(self.api_get(peer, "/readyz"), release)

    def verify_ready(self, value: object, release: Mapping[str, Any]):
        """Require the reranker, unless the settings turn it off."""
        api = self.get("deployment", api_name(release["slot"]))
        [container] = api["spec"]["template"]["spec"]["containers"]
        off = {"name": "SEARCH_API_RERANK_ENABLED", "value": "0"}
        reranker = off not in container["env"]
        verify_ready(value, release["documents"], reranker=reranker)

    def switch(
        self,
        service: Mapping[str, Any],
        expected_slot: str,
        target_slot: str,
        *,
        timeout: float = 35,
    ):
        check(service["spec"]["selector"][SLOT] == expected_slot)
        changes = [
            {
                "op": "test",
                "path": "/spec/selector/" + SLOT,
                "value": expected_slot,
            },
            {
                "op": "replace",
                "path": "/spec/selector/" + SLOT,
                "value": target_slot,
            },
        ]
        patch = guarded_patch(service["metadata"], changes, fence=True)
        self.call(
            "patch",
            "service",
            API,
            "--type=json",
            "-p",
            json.dumps(patch),
            timeout=timeout,
        )
        return patch[-1]["value"][SWITCH]

    def create(self, kind: str, object_name: str, **fields: object):
        self.call(
            "create",
            "-f",
            "-",
            "-o",
            "json",
            body={
                "apiVersion": "apps/v1" if kind == "Deployment" else "v1",
                "kind": kind,
                "metadata": {"name": object_name},
                **fields,
            },
        )
