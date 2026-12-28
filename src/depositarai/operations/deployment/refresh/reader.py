"""Start and stop the Pod that opens the files of new datasets.

The files come from strangers, so nothing else opens them. The Pod runs from
the start of the download until the new catalog is built.
"""

from __future__ import annotations

import copy
import json
import subprocess
import sys
import time
from collections.abc import Mapping
from contextlib import contextmanager
from http.client import HTTPException
from typing import TYPE_CHECKING, Any

from depositarai.operations.documents import extractor, pending_extraction
from depositarai.operations.metadata_sync import transport
from depositarai.serialization import strict_json

if TYPE_CHECKING:
    from .run import Cluster

NAME = "resource-extractor"
PORT = 8002
# The Pod had the time of the download already, also to get its image.
START_SECONDS = 60
STOP_SECONDS = 35
_ERRORS = (OSError, ValueError, KeyError, subprocess.SubprocessError)


class Reader:
    """Run the Pod inside a ``with`` block, and send it one file at a time.

    A Pod that doesn't start or stop is no reason to end the refresh.
    """

    def __init__(self, cluster: Cluster):
        # Its own copy, because it must stop even if the time is up.
        self.cluster = copy.copy(cluster)
        self.image = self.address = ""

    def __enter__(self):
        self._scale(1)
        return self

    def __exit__(self, *_: object):
        self.cluster.deadline = time.monotonic() + STOP_SECONDS
        self._scale(0)

    def _scale(self, replicas: int):
        patch = json.dumps({"spec": {"replicas": replicas}})
        try:
            self.cluster.call(
                "patch", "deployment", NAME, "--type=merge", "-p", patch
            )
        except _ERRORS as error:
            detail = type(error).__name__
            print(f"k3s_refresh_reader_failed {detail}", file=sys.stderr)

    def wait(self):
        """Wait until the Pod is ready, or stop the reading for tonight."""
        try:
            self.cluster.call(
                "rollout",
                "status",
                "deployment/" + NAME,
                timeout=START_SECONDS,
                kubectl_timeout_margin=5,
            )
            [pod] = [
                pod
                for pod in self.cluster.get(
                    "pods", "-l", "app.kubernetes.io/component=" + NAME
                )["items"]
                if not pod["metadata"].get("deletionTimestamp")
            ]
            [container] = pod["spec"]["containers"]
            _, self.image = container["image"].split("@")
            self.address = f"http://{pod['status']['podIP']}:{PORT}"
        except _ERRORS:
            raise pending_extraction.StoppedError(
                "reader_not_started"
            ) from None

    def answers(self):
        """Tell whether the service in the Pod runs.

        It ends if a file leaves a process behind, and Kubernetes starts it
        again. The address stays the same.
        """
        try:
            return bool(self._ask("/healthz", time.monotonic() + 5, 100))
        except (OSError, ValueError, HTTPException):
            return False

    def read(
        self, raw: bytes, file_format: str, encoding: str, deadline: float
    ):
        """Return the report of the Pod, which nobody has checked yet."""
        path = f"/read/{file_format}/{encoding}/first_record"
        limit = extractor.MAX_REPORT_BYTES
        longest = time.monotonic() + pending_extraction.READ_SECONDS
        return strict_json(self._ask(path, min(deadline, longest), limit, raw))

    def _ask(
        self,
        path: str,
        deadline: float,
        limit: int,
        body: bytes | None = None,
    ):
        url = self.address + path
        return transport.fetch_bytes(url, deadline, limit=limit, body=body)


def limits(config: Mapping[str, Any]):
    """Read the settings for the files, or raise an error for a wrong one."""
    return pending_extraction.Limits(**config.get("files", {}))


@contextmanager
def reading(
    cluster: Cluster, config: Mapping[str, Any], active: Mapping[str, Any]
):
    """Run the Pod and yield the new-file step for ``stage-catalog``.

    The step is None if the settings switch it off.
    """
    tonight = limits(config)
    if not tonight.per_night:
        yield None
        return
    with Reader(cluster) as reader:
        yield pending_extraction.PendingExtraction(
            reader, tonight, config["root"], active["manifest"]
        )
