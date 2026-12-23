"""Start the shipped API with its own command inside the built image."""

import json
import os
import signal
import subprocess
import time
import unittest
from http.client import HTTPConnection

from depositarai.operations.shared.paths import repository_root
from tests.support.sealed_catalog_fixture import SealedCatalogFixture, _record

IMAGE_SOURCE = "/app"
START_SECONDS = 60


def image_command():
    dockerfile = repository_root() / "deploy/docker/api/Dockerfile"
    (command,) = (
        json.loads(line.removeprefix("CMD "))
        for line in dockerfile.read_text().splitlines()
        if line.startswith("CMD ")
    )
    return command


def health(process):
    """Return the first health reply of a starting server."""
    deadline = time.monotonic() + START_SECONDS
    while time.monotonic() < deadline and process.poll() is None:
        connection = HTTPConnection("127.0.0.1", 8000, timeout=5)
        try:
            connection.request("GET", "/healthz")
            response = connection.getresponse()
            return response.status, json.load(response)
        except ConnectionRefusedError:
            time.sleep(0.1)
        finally:
            connection.close()
    raise AssertionError("The API did not start.")


class APIStartTests(unittest.TestCase):
    def test_shipped_command_serves_a_verified_catalog(self):
        catalog = SealedCatalogFixture([_record(1, "rain-gauges")])
        self.addCleanup(catalog.close)
        # The image's own files, not the tested checkout, must serve this.
        with subprocess.Popen(
            image_command(),
            cwd=IMAGE_SOURCE,
            env={
                **os.environ,
                "SEARCH_API_BUNDLE_PATH": str(catalog.path),
                "SEARCH_API_MANIFEST_SHA256": catalog.manifest_sha256,
            },
        ) as process:
            try:
                self.assertEqual((200, {"status": "ok"}), health(process))
                process.send_signal(signal.SIGTERM)
                self.assertIn(process.wait(20), (0, -signal.SIGTERM))
            finally:
                process.kill()
