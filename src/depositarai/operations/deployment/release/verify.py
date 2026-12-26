"""Wait for the routed API Pod and check its version through the Service."""

import os
import re
import time
from collections.abc import Iterable, Mapping
from contextlib import closing, suppress
from http.client import HTTPConnection, HTTPException
from ipaddress import IPv4Address
from pathlib import Path
from socket import SHUT_RDWR, socket
from threading import Timer
from typing import Any, NamedTuple

from depositarai.operations.deployment.opensearch_tls import read_bounded
from depositarai.operations.deployment.refresh.record import (
    API,
    MAX_BYTES,
    SETTINGS,
    as_owner,
)
from depositarai.operations.deployment.release.commands import (
    ReleaseCommands,
    ReleaseError,
    _api_container,
    _require,
)
from depositarai.operations.deployment.release.units import (
    installed_refresh,
)
from depositarai.secrets import read_secret
from depositarai.serialization import strict_json
from depositarai.transport.version import CONVERSATION_CONTRACT_VERSION

VERSION_SECONDS = 30
ENDPOINT_MARGIN = 30
RS_REVISION = "deployment.kubernetes.io/revision"


class VersionPlan(NamedTuple):
    key: str
    expected: Mapping[str, Any]
    incumbent: Mapping[str, Any] | None


class RoutedVerification(ReleaseCommands):
    """Read the new routed endpoint and API version after rollout."""

    def items(self, resource: str, *filters: str, timeout: float):
        output = self.kube(
            "get", resource, *filters, "-o", "json", timeout=timeout
        )
        return strict_json(output)["items"]

    def routed_service(self, *, timeout: float = 20):
        if (service := self.check_route(timeout=timeout)) is None:
            raise ReleaseError("missing routed API Service")
        return service

    def template_hash(self, row: Mapping[str, Any], timeout: float):
        meta, selector = row["metadata"], row["spec"]["selector"]
        labels = _labels(selector["matchLabels"])
        sets = self.items("replicasets", "-l", labels, timeout=timeout)
        [current] = [
            rs["metadata"]["labels"]["pod-template-hash"]
            for rs in sets
            if (rs["metadata"].get("annotations") or {}).get(RS_REVISION)
            == meta["annotations"][RS_REVISION]
            and meta["uid"]
            in [ref.get("uid") for ref in rs["metadata"]["ownerReferences"]]
        ]
        return current

    def wait_endpoint(self, row: Mapping[str, Any], deadline: float):
        def remaining():
            seconds = deadline - time.monotonic()
            _require(seconds > 0, "routed endpoint budget")
            return min(20, seconds)

        current = self.template_hash(row, remaining())
        labels = _labels(self.route_selector())
        while True:
            service = self.routed_service(timeout=remaining())
            pods = self.items("pods", "-l", labels, timeout=remaining())
            active = _active_pods(pods)
            selector = f"kubernetes.io/service-name={API}"
            slices = self.items(
                "endpointslices", "-l", selector, timeout=remaining()
            )
            ready = _ready_uids(slices)
            new = [p["metadata"]["uid"] for p in active if _new(p, current)]
            wait = remaining()
            if len(active) == 1 and new and ready == new:
                return str(IPv4Address(service["spec"]["clusterIP"]))
            time.sleep(min(0.5, wait))

    def read_versions(self, row: Mapping[str, Any]):
        if self.refresh_root is None:
            raise ReleaseError("missing refresh root")
        key, expected = _version_plan(row, self.manifest, self.refresh_root)
        peer = str(IPv4Address(self.routed_service()["spec"]["clusterIP"]))
        incumbent = None
        try:
            reply = read_routed_version(peer, key, 5)
            if (
                re.fullmatch("[0-9a-f]{40}", reply["revision"])
                and reply["catalog_manifest_sha256"]
                == expected["catalog_manifest_sha256"]
                and type(reply["conversation_contract_version"]) is int
            ):
                incumbent = {field: reply[field] for field in expected}
        except (ReleaseError, HTTPException, OSError, KeyError, TypeError):
            pass
        state = "ok" if incumbent else "unavailable"
        print(f"routed_version_baseline={state}", flush=True)
        return VersionPlan(key, expected, incumbent)


def _new(pod: Mapping[str, Any], template_hash: str):
    return pod["metadata"]["labels"].get(
        "pod-template-hash"
    ) == template_hash and any(
        c.get("type") == "Ready" and c.get("status") == "True"
        for c in pod["status"].get("conditions", ())
    )


def _active_pods(pods: Iterable[Mapping[str, Any]]):
    return [
        pod
        for pod in pods
        if not pod["metadata"].get("deletionTimestamp")
        and pod["status"].get("phase") not in {"Failed", "Succeeded"}
    ]


def _ready_uids(slices: Iterable[Mapping[str, Any]]):
    return [
        endpoint.get("targetRef", {}).get("uid")
        for item in slices
        for endpoint in item["endpoints"]
        if endpoint["conditions"].get("ready") is True
    ]


def _labels(selector: Mapping[str, str]):
    return ",".join(f"{key}={value}" for key, value in selector.items())


def _version_plan(
    row: Mapping[str, Any], expected_manifest: str | None, refresh_root: Path
):
    revision = os.environ.get("K3S_RELEASE_REVISION", "")
    _require(re.fullmatch(r"[0-9a-f]{40}", revision), "routed API revision")
    [manifest] = [
        entry["value"]
        for entry in _api_container(row)["env"]
        if entry["name"] == "SEARCH_API_MANIFEST_SHA256"
    ]
    _require(
        manifest == expected_manifest
        and re.fullmatch(r"[0-9a-f]{64}", manifest),
        "routed API manifest",
    )
    # The refresh reads the routed API with the same key.
    with as_owner(refresh_root):
        # install holds the site lock. A disabled refresh may have no unit,
        # or the shared unit may now belong to a different site.
        if os.environ.get("SITE_LOCK"):
            config = refresh_root / SETTINGS
        else:
            _, config = installed_refresh()
        settings = strict_json(read_bounded(config, MAX_BYTES))
        key = read_secret(Path(settings["api_key"]))
    return key, {
        "revision": revision,
        "catalog_manifest_sha256": manifest,
        "conversation_contract_version": CONVERSATION_CONTRACT_VERSION,
    }


def _end_request(sock: socket):
    with suppress(OSError):
        sock.shutdown(SHUT_RDWR)


def read_routed_version(peer: str, key: str, timeout: float):
    """Read the authenticated Service version within the call budget."""
    deadline = time.monotonic() + timeout
    with closing(HTTPConnection(peer, 8000, timeout=timeout)) as connection:
        connection.connect()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        # A peer that trickles bytes can keep a socket's idle timeout alive.
        timer = Timer(remaining, _end_request, args=(connection.sock,))
        timer.start()
        try:
            body = _read_version(connection, key)
        finally:
            timer.cancel()
    _require(len(body) <= 16384, "routed version response size")
    try:
        return strict_json(body)
    except (ValueError, RecursionError):
        raise ReleaseError("routed version JSON") from None


def _read_version(connection: HTTPConnection, key: str):
    connection.request(
        "GET", "/v1/version", headers={"Authorization": "Bearer " + key}
    )
    with connection.getresponse() as response:
        _require(response.status == 200, f"routed HTTP {response.status}")
        try:
            return response.read(16385)
        except (HTTPException, OSError):
            raise ReleaseError("routed version response read") from None


def version_matches(version: object, expected: Mapping[str, Any]):
    """Check the version fields required by the caller."""
    return isinstance(version, dict) and all(
        type(version.get(key)) is type(value) and version.get(key) == value
        for key, value in expected.items()
    )


def _check_reply(
    version: object, expected: Mapping[str, Any] | None, stale: str | None
):
    if expected is None:
        raise ReleaseError("routed version baseline unavailable")
    if (
        isinstance(version, dict)
        and stale not in (None, expected["revision"])
        and version.get("revision") == stale
    ):
        return False
    _require(version_matches(version, expected), "routed version mismatch")
    return True


def _check_version(
    peer: str,
    key: str,
    expected: Mapping[str, Any] | None,
    stale: str | None,
    *,
    deadline: float,
    prefix: str = "",
):
    attempts, stale_answers, first_error = 0, 0, None
    try:
        while (remaining := deadline - time.monotonic()) > 0:
            attempts += 1
            try:
                version = read_routed_version(peer, key, min(5, remaining))
            except (
                ConnectionRefusedError,
                ConnectionResetError,
                TimeoutError,
            ) as error:
                first_error = first_error or type(error).__name__
                if attempts > 1:
                    raise ReleaseError("routed version transport") from None
                time.sleep(min(0.5, max(0, deadline - time.monotonic())))
                continue
            except (HTTPException, OSError):
                raise ReleaseError("routed version transport") from None
            if not _check_reply(version, expected, stale):
                # A node may still route to the draining Pod.
                stale_answers += 1
                time.sleep(min(0.5, max(0, deadline - time.monotonic())))
                continue
            _require(time.monotonic() < deadline, "routed version budget")
            return
        raise ReleaseError("routed version budget")
    except ReleaseError as error:
        first_error = first_error or str(error)
        raise
    finally:
        first_error = "none" if first_error is None else first_error
        print(f"{prefix}routed_version_attempts={attempts}", flush=True)
        print(
            f"{prefix}routed_version_stale_answers={stale_answers}", flush=True
        )
        print(f"{prefix}routed_version_first_error={first_error}", flush=True)
