"""Ask from the API image with the chart's egress, outside the route."""

import subprocess
from base64 import b64decode, b64encode
from collections.abc import Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager, suppress
from typing import Any
from uuid import uuid4

from depositarai.operations import image_registry, recipe_hash
from depositarai.operations.deployment.release.commands import (
    ReleaseError,
    _run,
)
from depositarai.serialization import compact_json, strict_json
from depositarai.transport.http import HTTPRequest, HTTPResponse

from . import inputs

CHECK_LABEL = "depositarai-model-check"
# Match the image pull in scripts/operations/k3s-pull-images.sh.
PULL_MINUTES = 30


# Only the private pipe carries the request or response. Neither goes in a
# Pod specification, a process argument, a log or a Kubernetes Secret.
_SEND = """
import json, sys
from base64 import b64decode, b64encode
from depositarai.transport.http import HTTPRequest, UrllibTransport

url, headers, body, seconds, limit = json.load(sys.stdin)
request = HTTPRequest("POST", url, tuple(map(tuple, headers)), b64decode(body))
try:
    reply = UrllibTransport().send(request, timeout=seconds, max_bytes=limit)
    body = b64encode(reply.body).decode()
    print(json.dumps([reply.status, reply.headers, body]))
except TimeoutError:
    print("timeout")
except OSError:
    print("connection")
"""


def _pipe(words: Sequence[str], data: bytes, timeout: float):
    """Keep even kubectl's error output private when it handles a request."""
    try:
        return subprocess.run(
            words, input=data, capture_output=True, check=True, timeout=timeout
        ).stdout
    except (OSError, subprocess.SubprocessError):
        raise ReleaseError("Check the model test Pod") from None


class Transport:
    def __init__(self, scope: Sequence[str], name: str):
        self.scope = scope
        self.name = name

    def send(self, request: HTTPRequest, *, timeout: float, max_bytes: int):
        data = compact_json(
            [
                request.url,
                request.headers,
                b64encode(request.body or b"").decode(),
                timeout,
                max_bytes,
            ]
        )
        reply = _pipe(
            (
                "kubectl",
                *self.scope,
                "exec",
                "-i",
                self.name,
                "--",
                "python",
                "-c",
                _SEND,
            ),
            data,
            timeout + 15,
        ).strip()
        if reply == b"timeout":
            raise TimeoutError
        if reply == b"connection":
            raise OSError
        try:
            status, headers, body = strict_json(reply)
            return HTTPResponse(
                status,
                tuple(map(tuple, headers)),
                b64decode(body, validate=True),
                request.url,
            )
        except (TypeError, ValueError, RecursionError):
            raise ReleaseError("the API check returned no result") from None


def _image():
    name = "conversation-api"
    recipe = recipe_hash.published_recipes()[name]
    try:
        digest = image_registry.published(name, recipe)
    except (image_registry.RegistryError, OSError, subprocess.SubprocessError):
        digest = None
    if not digest:
        raise ReleaseError("Check the published conversation-api image")
    return image_registry.reference(name, recipe, digest)


def _resources(rows: Sequence[Mapping[str, Any]], name: str, image: str):
    """Use a unique label so no existing Service or policy selects this Pod."""
    [api] = [
        row["spec"]["template"]["spec"]
        for row in rows
        if row["kind"] == "Deployment"
        and row["metadata"]["name"] == "conversation-api"
    ]
    labels = {"app.kubernetes.io/name": name, CHECK_LABEL: "true"}
    for row in rows:
        policy = row["metadata"]["name"]
        if row["kind"] != "NetworkPolicy" or not (
            policy == "shadow-dns"
            or policy.startswith("conversation-api-to-")
            and policy.endswith("-address")
        ):
            continue
        spec = row["spec"] | {"podSelector": {"matchLabels": labels}}
        yield {
            "apiVersion": row["apiVersion"],
            "kind": "NetworkPolicy",
            "metadata": {
                "name": f"{name}-{policy}",
                "labels": {CHECK_LABEL: "true"},
            },
            "spec": spec,
        }
    [container] = api["containers"]
    worker = {
        "name": "check",
        "image": image,
        "imagePullPolicy": "IfNotPresent",
        "securityContext": container["securityContext"],
        "resources": container["resources"],
        "command": ["python", "-c", "import time; time.sleep(600)"],
    }
    spec = {
        key: api[key]
        for key in (
            "securityContext",
            "affinity",
            "automountServiceAccountToken",
        )
    }
    yield {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": name, "labels": labels},
        "spec": spec
        | {
            "restartPolicy": "Never",
            "activeDeadlineSeconds": PULL_MINUTES * 60 + 600,
            "terminationGracePeriodSeconds": 5,
            "containers": [worker],
        },
    }


def remove_old(scope: Sequence[str]):
    """Remove the checks left by a stopped install in the claimed namespace."""
    delete = (
        "kubectl",
        *scope,
        "delete",
        "pod,networkpolicy",
        f"--selector={CHECK_LABEL}=true",
        "--ignore-not-found",
    )
    _pipe(delete, b"", 60)


@contextmanager
def _remove_on_exit(delete: Sequence[str]):
    try:
        yield
    except BaseException:
        # A lost connection must not hide the reason the check stopped.
        with suppress(ReleaseError):
            _pipe(delete, b"", 60)
        raise
    _pipe(delete, b"", 60)


@contextmanager
def probe(
    scope: Sequence[str], rows: Sequence[Mapping[str, Any]]
) -> Iterator[Transport]:
    """Create only fresh objects and remove each one even on a failed call."""
    name = f"model-check-{uuid4().hex}"
    guard = (
        inputs.ROOT / "deploy/charts/observability/files/image-filesystem.py"
    )
    with ExitStack() as cleanup:
        for obj in _resources(rows, name, _image()):
            data = compact_json(obj)
            command = ("kubectl", *scope)
            create = (*command, "create", "-f", "-")
            if obj["kind"] == "Pod":
                create = (
                    "python3",
                    "-I",
                    "-B",
                    str(guard),
                    "guard",
                    "/var/lib/rancher/k3s",
                    *create,
                )
            delete = (
                *command,
                "delete",
                obj["kind"].lower(),
                obj["metadata"]["name"],
                "--ignore-not-found",
            )
            cleanup.enter_context(_remove_on_exit(delete))
            _pipe(create, data, 60)
        print(
            "Waiting for the Pod that tests the model. Its image can take up "
            f"to {PULL_MINUTES} minutes.",
            flush=True,
        )
        _run(
            "kubectl",
            scope,
            "wait",
            (
                "--for=condition=Ready",
                f"pod/{name}",
                f"--timeout={PULL_MINUTES}m",
            ),
            timeout=PULL_MINUTES * 60 + 20,
        )
        yield Transport(scope, name)
