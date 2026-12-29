"""Provide a synthetic extraction report and a fake container runner."""

import copy
import hashlib
import json
import subprocess
from pathlib import Path

from depositarai.operations.documents import extractor
from tests.support.extraction import csv_result

IMAGE = {
    "image_id": "sha256:" + "b" * 64,
    "source_sha256": "a" * 64,
    "base_image": extractor.BASE_IMAGE,
}


def report(raw=b"station,pH\nA,7.2\n"):
    return csv_result(
        input_sha256=hashlib.sha256(raw).hexdigest(),
        columns=["station", "pH"],
        text="station: A pH: 7.2",
    )


class FakeDocker:
    def __init__(self, image=None, output=None, raw_output=None):
        self.image = copy.deepcopy(IMAGE if image is None else image)
        self.output = output
        self.raw_output = raw_output
        self.calls = []
        self.exists = True
        self.build_context_files = None
        self.snapshot_bytes = None
        self.snapshot_stat = None
        self.on_run = None
        self.run_error = None

    def __call__(self, argv, *, timeout, environment, cwd=None):
        self.calls.append((list(argv), timeout, environment))
        self.assert_isolated_client(argv, environment)
        arguments = argv[5:]
        if arguments[:2] == ["image", "inspect"]:
            if not self.exists:
                return subprocess.CompletedProcess(
                    argv, 1, b"", b"No such image"
                )
            metadata = {
                "Id": self.image["image_id"],
                "Config": {
                    "Labels": {
                        "org.depositarai.extractor.source-sha256": self.image[
                            "source_sha256"
                        ],
                        "org.depositarai.extractor.base": self.image[
                            "base_image"
                        ],
                    }
                },
            }
            return subprocess.CompletedProcess(
                argv, 0, json.dumps(metadata).encode(), b""
            )
        if arguments[:2] == ["buildx", "bake"]:
            labels = {
                value.split("=", 1)[0].removeprefix(
                    "resource-extractor.labels."
                ): value.split("=", 1)[1]
                for index, value in enumerate(arguments)
                if index and arguments[index - 1] == "--set"
            }
            self.image["source_sha256"] = labels[
                "org.depositarai.extractor.source-sha256"
            ]
            self.exists = True
            context = Path(cwd)
            self.build_context_files = {
                str(path.relative_to(context))
                for path in context.rglob("*")
                if path.is_file()
            }
            return subprocess.CompletedProcess(argv, 0, b"built", b"")
        if arguments[0] == "run":
            if self.run_error:
                raise self.run_error
            mount = arguments[arguments.index("--mount") + 1]
            snapshot = Path(mount.split("src=", 1)[1].split(",dst=", 1)[0])
            self.snapshot_bytes = snapshot.read_bytes()
            self.snapshot_stat = snapshot.stat()
            if self.on_run:
                self.on_run()
            value = (
                report(self.snapshot_bytes)
                if self.output is None
                else self.output
            )
            encoded = (
                json.dumps(value).encode()
                if self.raw_output is None
                else self.raw_output
            )
            return subprocess.CompletedProcess(argv, 0, encoded, b"")
        if arguments[:2] == ["rm", "--force"]:
            return subprocess.CompletedProcess(argv, 0, b"removed", b"")
        raise AssertionError(arguments)

    @staticmethod
    def assert_isolated_client(argv, environment):
        assert argv[:4] == [
            "docker",
            "--host",
            "unix:///var/run/docker.sock",
            "--config",
        ]
        assert json.loads((Path(argv[4]) / "config.json").read_text()) == {
            "auths": {}
        }
        assert set(environment) == {"PATH", "LANG", "LC_ALL"}
