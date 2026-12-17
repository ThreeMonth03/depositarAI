"""Restore admission with synthetic packages and an optional CPU daemon."""

import contextlib
import gzip
import io
import json
import os
import socket
import subprocess
import tarfile
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import repeat
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from search.operations import cli, config, lifecycle
from search.operations.deployment import composition
from search.operations.deployment.images import build
from search.operations.deployment.payload import admission, identity, restore
from search.operations.deployment.payload.plan import (
    BUILT_ROLES,
    IMAGE_ROLES,
    REGISTRY_IMAGES,
)
from search.operations.shared import persistent_usage, private_io
from tests.unit.deployment.network_fixtures import NetworkCommands
from tests.unit.deployment.payload import test_restore
from tests.unit.deployment.payload.fixtures import record
from tests.unit.operations.test_config import UUIDS
from tests.unit.operations.test_doctor import FakeRunner

pytestmark = [pytest.mark.integration, pytest.mark.host_runtime]


RUN_DOCKER = build._run


class PayloadCase(unittest.TestCase):
    def setUp(self):
        self.payload = test_restore.ProductRestoreTests()
        self.addCleanup(self.payload.doCleanups)
        self.payload.setUp()
        self.options = SimpleNamespace(
            package=self.payload.package,
            expected_revision=self.payload.revision,
            expected_manifest_sha256=self.payload.anchor,
        )

    def checks(self, report):
        return {row["name"]: row["code"] for row in report["checks"]}

    def restore_admission(self):
        with restore.authenticated_package(
            self.payload.package, self.payload.revision, self.payload.anchor
        ) as (fd, raw, value):
            restore.verify_retained_payload(
                fd, self.payload.package, value, raw, self.payload.anchor
            )


class FakeDaemon:
    def __init__(self, payload):
        self.calls = []
        self.missing = set()
        self.ids = None
        self.product_ids = repeat("fixture-daemon")
        self.root = payload.root
        self.images = {}
        self.pool = NetworkCommands()
        for identifier, raw in payload.docker.configs.items():
            value = json.loads(raw)
            self.images[identifier] = {
                "Id": identifier,
                "Os": value["os"],
                "Architecture": value["architecture"],
                "Config": value["config"],
            }
        for role in REGISTRY_IMAGES:
            image = payload.manifest["images"][role]
            inspection = self.images[image["image_id"]]
            inspection["RepoDigests"] = [
                identity.registry_digest(image["reference"])
            ]
            self.images[image["reference"]] = inspection

    def __call__(self, argv, *, timeout, environment):
        arguments = argv[5:]
        self.calls.append(arguments)
        assert not list(Path(argv[4]).iterdir())
        assert "DOCKER_HOST" not in environment
        pool_output = self.pool.call(arguments)
        if pool_output is not None:
            return subprocess.CompletedProcess(argv, 0, pool_output, b"")
        if arguments[:2] == ["image", "inspect"]:
            value = self.images.get(arguments[-1])
        elif arguments[:2] == ["info", "--format"]:
            value = self.info(argv[2], arguments[-1])
        elif arguments[:2] == ["version", "--format"]:
            value = {"Version": "29.7.2"}
        elif arguments == ["compose", "version", "--short"]:
            return subprocess.CompletedProcess(argv, 0, b"2.40.0", b"")
        else:
            raise AssertionError(f"Unexpected daemon command: {arguments}")
        if value is None or arguments[-1] in self.missing:
            return subprocess.CompletedProcess(argv, 1, b"", b"PRIVATE OUTPUT")
        return subprocess.CompletedProcess(argv, 0, json.dumps(value), b"")

    def info(self, host, template):
        if template == "{{json .ID}}":
            if host == build.DOCKER_HOST:
                return next(self.product_ids)
            return "fixture-daemon" if self.ids is None else next(self.ids)
        if template == "{{json .Runtimes}}":
            return {"nvidia": {}}
        if template == "{{json .DockerRootDir}}":
            return str(self.root)
        raise AssertionError(f"Unexpected daemon field: {template}")


class RestoreAdmissionTests(PayloadCase):
    def setUp(self):
        super().setUp()
        self.daemon = FakeDaemon(self.payload)
        self.daemon.pool.mock_routes(self)
        self.host = FakeRunner()
        self.host.revision = self.payload.revision
        server = socket.socket(socket.AF_UNIX)
        self.addCleanup(server.close)
        socket_path = self.payload.root / "docker.sock"
        server.bind(str(socket_path))
        self.options.docker_socket = socket_path
        self.options.min_driver_version = "580.126"
        self.options.min_state_free_bytes = 1
        self.options.min_docker_free_bytes = 1
        self.options.config = self.payload.root / "product.json"
        self.options.restored_source = None
        self.config = self.make_config()

    def make_config(self):
        root = self.payload.root
        value = {
            "schema_version": 2,
            "catalog_storage": "docker-volume",
            "cache_ttl_seconds": 0,
            "state_root": str(root / "state"),
            **{
                f"{role}_model_root": str(
                    self.payload.package / "models" / role
                )
                for role in ("api", "embedding", "reranker")
            },
            "gpus": {
                "scope": UUIDS[0],
                "planner": list(UUIDS[1:3]),
                "reranker": UUIDS[3],
            },
        }
        self.payload.write(root, "product.json", private_io.canonical(value))
        return config.load_config(
            self.options.config, repo_root=self.payload.repo
        )

    def preflight(self):
        return admission.preflight(
            self.options,
            repo_root=self.payload.repo,
            host_runner=self.host,
            docker_runner=self.daemon,
        )

    def verify(self):
        report = admission.verify_loaded(
            self.options, docker_runner=self.daemon
        )
        self.assertFalse(report["install_complete"])
        self.assertFalse(report["runtime_install_verified"])
        self.assertNotIn("PRIVATE", json.dumps(report))
        return report

    def test_source_restore_does_not_grant_runtime_admission(self):
        result = self.payload.restore()
        self.assertFalse(result["install_complete"])
        self.assertEqual(
            set(result["phase_timings_seconds"]),
            {
                "payload_verification",
                "source_restore",
            },
        )
        self.assertNotIn("phase_timings", result)
        self.assertEqual([], self.daemon.calls)
        self.options.config.unlink()
        (self.payload.package / "images.tar").unlink()
        report = self.preflight()
        self.assertEqual("blocked", report["status"])
        self.assertEqual(
            "product_restore_asset_missing", self.checks(report)["package"]
        )
        self.assertEqual(
            "configuration_missing", self.checks(report)["configuration"]
        )
        self.assertIn("host_preflight", report["not_run"])
        self.assertEqual([], self.daemon.calls)

    def test_reports_record_phase_durations_in_seconds(self):
        lifecycle.prepare_secrets(self.config, repo_root=self.payload.repo)
        for report, phases in (
            (
                self.preflight(),
                {"payload", "private_configuration", "host_preflight"},
            ),
            (self.verify(), {"archive", "loaded_images"}),
        ):
            with self.subTest(stage=report["stage"]):
                self.assertEqual("ok", report["status"])
                self.assertNotIn("phase_timings", report)
                durations = report["phase_timings_seconds"]
                self.assertEqual(phases, set(durations))
                for seconds in durations.values():
                    self.assertIsInstance(seconds, float)
                    self.assertGreaterEqual(seconds, 0)

    def test_declared_catalog_receipt_missing_blocks_offline_and_preflight(
        self,
    ):
        payload = self.payload
        payload.manifest["catalog_image_receipt"] = {
            "path": "catalog-images.json",
            "sha256": payload.manifest["catalog"]["image_receipt_sha256"],
        }
        payload.publish_manifest()
        self.options.expected_manifest_sha256 = payload.anchor
        with self.subTest(stage="offline"):
            payload.rejected("asset_missing")
            self.assertFalse(payload.destination.exists())
        with self.subTest(stage="preflight"):
            report = self.preflight()
            self.assertEqual("blocked", report["status"])
            self.assertEqual(
                "product_restore_asset_missing", self.checks(report)["package"]
            )

    def test_preflight_checks_private_credentials_and_host_without_probes(
        self,
    ):
        blocked = self.preflight()
        self.assertEqual(
            "credentials_missing", self.checks(blocked)["credentials"]
        )
        self.assertEqual("blocked", blocked["status"])
        lifecycle.prepare_secrets(self.config, repo_root=self.payload.repo)
        result = self.preflight()
        self.assertEqual("ok", result["status"], result["checks"])
        self.assertEqual(
            "credentials_verified", self.checks(result)["credentials"]
        )
        self.assertFalse(result["install_complete"])
        self.assertIn("container_mount_probe", result["not_run"])
        self.assertNotIn(str(self.payload.root), json.dumps(result))
        self.assertNotIn(UUIDS[0], json.dumps(result))
        self.assertEqual(
            result["daemon_id_sha256"], self.verify()["daemon_id_sha256"]
        )
        self.assertTrue(
            all(
                argv[0] in {"info", "version", "compose", "image"}
                or argv[:2]
                in (
                    ["network", "ls"],
                    ["network", "inspect"],
                    ["context", "inspect"],
                )
                for argv in self.daemon.calls
            )
        )

    def test_network_state_storage_warning_allows_preflight(self):
        self.host.filesystem = "nfs4"
        lifecycle.prepare_secrets(self.config, repo_root=self.payload.repo)
        report = self.preflight()
        self.assertEqual("ok", report["status"], report["checks"])
        self.assertEqual(
            "state_storage_network_filesystem",
            self.checks(report)["state_storage"],
        )

    def test_preflight_does_not_depend_on_persistent_usage_inventory(self):
        lifecycle.prepare_secrets(self.config, repo_root=self.payload.repo)
        with (
            mock.patch.object(
                admission.doctor, "USAGE_TIMEOUT_SECONDS", 0.05, create=True
            ),
            mock.patch.object(
                persistent_usage,
                "path_bytes",
                side_effect=lambda *a, **k: time.sleep(2),
            ),
        ):
            report = self.preflight()
        self.assertEqual("ok", report["status"], report["checks"])
        self.assertNotIn("persistent_usage", self.checks(report))
        self.assertEqual(
            "space_available", self.checks(report)["state_capacity"]
        )

    def test_old_driver_missing_daemon_gpu_and_shared_space_block(self):
        self.options.min_driver_version = "581.1"
        self.options.min_state_free_bytes = 11
        self.options.min_docker_free_bytes = 11
        filesystem = SimpleNamespace(f_bavail=20, f_frsize=1, f_flag=0)
        with mock.patch.object(
            admission.os, "statvfs", return_value=filesystem
        ):
            report = self.preflight()
        self.assertEqual("driver_minimum_unmet", self.checks(report)["driver"])
        self.assertEqual(
            "space_available", self.checks(report)["state_capacity"]
        )
        self.assertEqual(
            "space_insufficient", self.checks(report)["shared_capacity"]
        )
        self.host.fail = lambda argv: argv[0] == "nvidia-smi"
        self.options.docker_socket = self.payload.root / "no-daemon.sock"
        report = self.preflight()
        self.assertEqual("docker_failed", self.checks(report)["daemon"])
        self.assertEqual("gpus_failed", self.checks(report)["gpus"])
        self.assertEqual("driver_not_observed", self.checks(report)["driver"])
        self.assertEqual(
            "space_unverified", self.checks(report)["docker_capacity"]
        )

    def test_read_only_docker_storage_blocks_even_with_free_capacity(self):
        lifecycle.prepare_secrets(self.config, repo_root=self.payload.repo)

        def statvfs(path):
            flags = os.ST_RDONLY if path == self.daemon.root else 0
            return SimpleNamespace(f_bavail=100, f_frsize=1, f_flag=flags)

        with mock.patch.object(admission.os, "statvfs", side_effect=statvfs):
            report = self.preflight()
        self.assertEqual(
            "space_read_only", self.checks(report)["docker_capacity"]
        )
        self.assertEqual(
            "space_available", self.checks(report)["state_capacity"]
        )
        self.assertEqual("blocked", report["status"])

    def test_non_product_daemon_cannot_grant_restore_admission(self):
        lifecycle.prepare_secrets(self.config, repo_root=self.payload.repo)
        self.daemon.product_ids = repeat("other-daemon")
        for check in (self.preflight, self.verify):
            with self.subTest(check=check.__name__):
                result = check()
                self.assertEqual(
                    "docker_product_daemon_mismatch",
                    self.checks(result)["daemon"],
                )
                self.assertEqual("blocked", result["status"])
                self.assertNotIn("daemon_id_sha256", result)
        self.assertTrue(
            all(
                call == ["info", "--format", "{{json .ID}}"]
                for call in self.daemon.calls
            )
        )

    def test_unavailable_product_daemon_cannot_grant_admission(self):
        self.daemon.product_ids = repeat(None)
        result = self.verify()
        self.assertEqual(
            "docker_product_daemon_unavailable", self.checks(result)["daemon"]
        )
        self.assertEqual("blocked", result["status"])

    def test_product_daemon_change_cannot_grant_image_admission(self):
        self.daemon.product_ids = iter(("fixture-daemon", "other-daemon"))
        result = self.verify()
        self.assertEqual(
            "docker_product_daemon_mismatch", self.checks(result)["daemon"]
        )
        self.assertEqual("blocked", result["status"])

    def test_bad_anchor_cannot_select_images_or_report_success(self):
        self.options.expected_manifest_sha256 = "a" * 64
        result = self.verify()
        self.assertEqual("blocked", result["status"])
        self.assertEqual(
            "product_restore_manifest_digest_mismatch",
            self.checks(result)["package"],
        )
        self.assertFalse(result["registry_identity_restore_verified"])
        self.assertEqual([], self.daemon.calls)

    def test_archive_bytes_must_still_match_the_trusted_manifest(self):
        archive = self.payload.package / "images.tar"
        raw = archive.read_bytes()
        archive.write_bytes(raw[:-1] + b"X")
        result = self.verify()
        self.assertEqual("blocked", result["status"])
        self.assertEqual(
            "product_restore_asset_digest_mismatch",
            self.checks(result)["package"],
        )
        self.assertEqual([], self.daemon.calls)

    def test_preflight_cli_reports_missing_config_without_using_runtime_mode(
        self,
    ):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = cli.main(
                [
                    "doctor",
                    "--package",
                    str(self.payload.package),
                    "--expected-revision",
                    self.payload.revision,
                    "--expected-manifest-sha256",
                    self.payload.anchor,
                    "--docker-socket",
                    str(self.options.docker_socket),
                    "--min-driver-version",
                    "580.126",
                    "--min-state-free-bytes",
                    "1",
                    "--min-docker-free-bytes",
                    "1",
                ]
            )
        self.assertEqual(1, status)
        report = json.loads(output.getvalue())
        self.assertEqual(
            "configuration_missing", self.checks(report)["configuration"]
        )
        self.assertEqual("payload_verified", self.checks(report)["package"])
        self.assertFalse(report["install_complete"])

    def test_preflight_can_check_the_restored_checkout(self):
        restored = self.payload.restore()
        self.options.restored_source = Path(restored["source_directory"])
        lifecycle.prepare_secrets(self.config, repo_root=self.payload.repo)
        report = self.preflight()
        self.assertEqual("ok", report["status"], report["checks"])
        git_commands = [
            argv for argv, _ in self.host.calls if argv[0] == "git"
        ]
        self.assertTrue(git_commands)
        self.assertTrue(
            all(
                str(self.options.restored_source) in argv
                for argv in git_commands
            )
        )

    def test_every_built_role_rejects_a_wrong_revision(self):
        self.assertEqual("ok", self.verify()["status"])
        for role in BUILT_ROLES:
            entry = self.payload.manifest["images"][role]
            labels = self.daemon.images[entry["image_id"]]["Config"]["Labels"]
            with (
                self.subTest(role=role),
                mock.patch.dict(
                    labels, {"org.opencontainers.image.revision": "0" * 40}
                ),
            ):
                report = self.verify()
                self.assertEqual("blocked", report["status"])
                self.assertEqual(
                    "product_package_image_source_mismatch",
                    self.checks(report)[role],
                )

    def test_image_and_ollama_fail_closed(self):
        images = self.payload.manifest["images"]
        web = self.daemon.images[images["web"]["image_id"]]
        registry = self.daemon.images[images["ollama"]["image_id"]]
        for inspection, mutation, role, code in (
            (
                web,
                {"Id": "sha256:" + "b" * 64},
                "web",
                "image_identity_mismatch",
            ),
            (web, {"Architecture": "arm64"}, "web", "image_identity_mismatch"),
            (
                web["Config"],
                {"Env": ["PATH=PRIVATE"]},
                "web",
                "image_environment_changed",
            ),
            (
                registry,
                {"RepoDigests": None},
                "ollama",
                "registry_digest_mismatch",
            ),
            (
                registry,
                {"RepoDigests": ["ollama/ollama@sha256:" + "b" * 64]},
                "ollama",
                "registry_digest_mismatch",
            ),
        ):
            with (
                self.subTest(role=role, code=code),
                mock.patch.dict(inspection, mutation),
            ):
                result = self.verify()
                self.assertEqual("blocked", result["status"])
                self.assertEqual(
                    "product_package_" + code, self.checks(result)[role]
                )
        self.daemon.missing.add(images["ollama"]["reference"])
        self.assertEqual(
            "registry_reference_unavailable",
            self.checks(self.verify())["ollama"],
        )
        self.daemon.missing = {images["web"]["image_id"]}
        self.assertEqual(
            "image_unavailable", self.checks(self.verify())["web"]
        )

    def test_daemon_change_cannot_grant_image_admission(self):
        self.daemon.ids = iter(("fixture-daemon", "fixture-second"))
        result = self.verify()
        self.assertEqual("blocked", result["status"])
        self.assertEqual(
            "docker_daemon_changed", self.checks(result)["daemon"]
        )
        self.assertFalse(result["registry_identity_restore_verified"])

    def test_oci_id_and_config_digest_are_independent(self):
        images = self.payload.manifest["images"]
        configs = {role: entry["image_id"] for role, entry in images.items()}
        _write_oci_archive(self.payload)
        self.payload.manifest["image_archive"].update(
            {
                **record((self.payload.package / "images.tar").read_bytes()),
                "format": "docker-save-oci-linux-amd64",
            }
        )
        self.payload.publish_manifest()
        self.options.expected_manifest_sha256 = self.payload.anchor
        for role, entry in images.items():
            identifier = entry["image_id"]
            inspection = self.daemon.images.pop(configs[role])
            inspection.update(Id=identifier, Descriptor={"digest": identifier})
            self.daemon.images[identifier] = inspection
        report = self.verify()
        self.assertEqual("ok", report["status"])
        for row in report["checks"]:
            role = row["name"]
            if role in images:
                self.assertEqual(configs[role], row["config_digest"])
                self.assertNotEqual(row["image_id"], row["config_digest"])
        self.daemon.images[images["web"]["image_id"]].pop("Descriptor")
        result = self.verify()
        self.assertEqual("blocked", result["status"])
        self.assertEqual(
            "image_descriptor_mismatch", self.checks(result)["web"]
        )


def _descriptor(content, mime):
    return {
        "mediaType": mime,
        "size": len(content),
        "digest": "sha256:" + record(content)["sha256"],
    }


def _manifest(config_descriptor, layer_descriptor):
    mime = "application/vnd.docker.distribution.manifest.v2+json"
    raw = private_io.canonical(
        {
            "schemaVersion": 2,
            "mediaType": mime,
            "config": config_descriptor,
            "layers": [layer_descriptor],
        }
    )
    return raw, _descriptor(raw, mime)


def _image_config(content):
    return _descriptor(
        content, "application/vnd.docker.container.image.v1+json"
    )


def _image_layer(content):
    raw = gzip.compress(content, mtime=0)
    return raw, _descriptor(
        raw, "application/vnd.docker.image.rootfs.diff.tar.gzip"
    )


def _start_registry(case, image_config, layer):
    config = _image_config(image_config)
    raw_layer, layer = _image_layer(layer)
    manifest, root = _manifest(config, layer)
    digest = root["digest"]
    paths = {"/v2/": ("application/json", b"{}", None)}
    for route, descriptor, raw in (
        ("blobs", config, image_config),
        ("blobs", layer, raw_layer),
        ("manifests", root, manifest),
    ):
        identifier = descriptor["digest"]
        paths[f"/v2/fixture/ollama/{route}/{identifier}"] = (
            descriptor["mediaType"],
            raw,
            identifier,
        )

    class Handler(BaseHTTPRequestHandler):
        def send_content(self, *, head):
            if self.path not in paths:
                self.send_error(404)
                return
            mime, content, digest = paths[self.path]
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Docker-Distribution-API-Version", "registry/2.0")
            if digest is not None:
                self.send_header("Docker-Content-Digest", digest)
            self.end_headers()
            if not head:
                self.wfile.write(content)

        def do_HEAD(self):
            self.send_content(head=True)

        def do_GET(self):
            self.send_content(head=False)

        def log_message(self, *_):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    case.addCleanup(server.server_close)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    case.addCleanup(server.shutdown)
    return f"127.0.0.1:{server.server_port}/fixture/ollama:fixture@{digest}"


def _blob_path(descriptor):
    return "blobs/sha256/" + descriptor["digest"][7:]


def _write_oci_archive(payload):
    layer, layer_descriptor = _image_layer(payload.docker.layer)
    layer_path = _blob_path(layer_descriptor)
    blobs, rows, roots = {layer_path: layer}, [], []
    for raw in payload.docker.configs.values():
        role = json.loads(raw)["config"]["Labels"]["fixture-role"]
        config = _image_config(raw)
        manifest, root = _manifest(config, layer_descriptor)
        blobs[_blob_path(config)] = raw
        blobs[_blob_path(root)] = manifest
        roots.append(
            {**root, "platform": {"os": "linux", "architecture": "amd64"}}
        )
        rows.append(
            {
                "Config": _blob_path(config),
                "Layers": [layer_path],
                "RepoTags": None,
            }
        )
        payload.manifest["images"][role]["image_id"] = root["digest"]
    blobs["oci-layout"] = private_io.canonical({"imageLayoutVersion": "1.0.0"})
    blobs["index.json"] = private_io.canonical(
        {"schemaVersion": 2, "manifests": roots}
    )
    blobs["manifest.json"] = private_io.canonical(rows)
    target = payload.package / "images.tar"
    with tarfile.open(target, "w") as archive:
        for name, raw in blobs.items():
            member = tarfile.TarInfo(name)
            member.size = len(raw)
            archive.addfile(member, io.BytesIO(raw))


@unittest.skipUnless(
    os.getenv("DEPOSITAR_FIXTURE_DOCKER_SOCKET"),
    "requires a disposable daemon",
)
class LoadedDockerTests(PayloadCase):
    def setUp(self):
        super().setUp()
        self.socket = Path(os.environ["DEPOSITAR_FIXTURE_DOCKER_SOCKET"])
        self.assertTrue(self.socket.parent.name.startswith("depositar-codex-"))
        self.client = tempfile.TemporaryDirectory()
        self.addCleanup(self.client.cleanup)
        self.assertEqual(b"", self.docker("image", "ls", "--quiet"))
        self.assertEqual(b"", self.docker("ps", "-aq"))
        self.oci = b"io.containerd.snapshotter.v1" in self.docker(
            "info", "--format", "{{json .DriverStatus}}"
        )
        self.networks = self.docker("network", "ls", "--quiet")
        self.ids = set()
        self.addCleanup(self.cleanup_images)

    @staticmethod
    def guarded_run(argv, **kwargs):
        if (Path.home() / ".config/depositarai/site-busy").exists():
            raise unittest.SkipTest("site-busy prohibits Docker commands")
        return RUN_DOCKER(argv, **kwargs)

    def docker(self, *arguments):
        result = self.guarded_run(
            [
                "docker",
                "--host",
                "unix://" + str(self.socket),
                "--config",
                self.client.name,
                *arguments,
            ],
            timeout=45,
            environment={"PATH": "/usr/local/bin:/usr/bin:/bin"},
        )
        self.assertEqual(0, result.returncode, result.stderr.decode()[:1000])
        return result.stdout

    def cleanup_images(self):
        for identifier in sorted(self.ids):
            self.docker("image", "rm", "--force", identifier)
        self.assertEqual(b"", self.docker("image", "ls", "--quiet"))
        self.assertEqual(b"", self.docker("ps", "-aq"))
        self.assertEqual(
            self.networks, self.docker("network", "ls", "--quiet")
        )

    def load(self):
        self.restore_admission()
        self.ids.update(
            entry["image_id"]
            for entry in self.payload.manifest["images"].values()
        )
        self.docker(
            "image",
            "load",
            "--input",
            str(self.payload.package / "images.tar"),
        )

    def verify_cli(self, status):
        output = io.StringIO()
        with (
            contextlib.redirect_stdout(output),
            mock.patch.object(build, "_run", side_effect=self.guarded_run),
            mock.patch.object(
                build, "DOCKER_HOST", "unix://" + str(self.socket)
            ),
        ):
            result = cli.main(
                [
                    "build-images",
                    "--package",
                    str(self.payload.package),
                    "--expected-revision",
                    self.payload.revision,
                    "--expected-manifest-sha256",
                    self.payload.anchor,
                    "--docker-socket",
                    str(self.socket),
                ]
            )
        self.assertEqual(status, result, output.getvalue())
        return json.loads(output.getvalue())

    def replace_web_revision_in_archive(self):
        web = self.payload.manifest["images"]["web"]
        configs = self.payload.docker.configs
        revised = json.loads(configs.pop(self.config_ids["web"]))
        revised["config"]["Labels"]["org.opencontainers.image.revision"] = (
            "0" * 40
        )
        raw = private_io.canonical(revised)
        web["image_id"] = "sha256:" + record(raw)["sha256"]
        configs[web["image_id"]] = raw
        self.payload.docker.images = dict.fromkeys(configs, {})
        self.write_archive()

    def write_archive(self):
        if self.oci:
            _write_oci_archive(self.payload)
            self.payload.manifest["image_archive"]["format"] = (
                "docker-save-oci-linux-amd64"
            )
        else:
            self.payload.make_archive()
        self.payload.manifest["image_archive"].update(
            record((self.payload.package / "images.tar").read_bytes())
        )
        self.payload.publish_manifest()

    def test_loaded_archives_and_registry_identity(self):
        entry = self.payload.manifest["images"]["ollama"]
        reference = _start_registry(
            self,
            self.payload.docker.configs[entry["image_id"]],
            self.payload.docker.layer,
        )
        with mock.patch.object(composition, "OLLAMA_IMAGE", reference):
            self.run_loaded_archives(reference)

    def run_loaded_archives(self, reference):
        self.config_ids = {
            role: entry["image_id"]
            for role, entry in self.payload.manifest["images"].items()
        }
        self.payload.manifest["images"]["ollama"]["reference"] = reference
        self.write_archive()
        self.load()
        missing = self.verify_cli(1)
        self.assertEqual(
            "product_package_registry_digest_mismatch",
            self.checks(missing)["ollama"],
        )
        self.docker("image", "pull", identity.registry_digest(reference))
        accepted = self.verify_cli(0)
        self.assertTrue(accepted["registry_identity_restore_verified"])
        self.assertFalse(accepted["install_complete"])
        images = {
            row["name"]: row
            for row in accepted["checks"]
            if row["name"] in IMAGE_ROLES
        }
        self.assertEqual(set(IMAGE_ROLES), set(images))
        for role, row in images.items():
            self.assertEqual(
                self.config_ids[role],
                row["config_digest"],
            )
            self.assertEqual(self.oci, row["image_id"] != row["config_digest"])
        self.replace_web_revision_in_archive()
        self.load()
        rejected = self.verify_cli(1)
        self.assertEqual(
            "product_package_image_source_mismatch",
            self.checks(rejected)["web"],
        )
        self.assertFalse(rejected["registry_identity_restore_verified"])
        self.assertFalse(rejected["install_complete"])
