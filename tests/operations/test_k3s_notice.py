"""Exercise the notice CLI through an isolated kubectl executable."""

import io
import json
import os
import runpy
import sys
import unittest
from base64 import b64encode
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from search.operations.cli import main
from search.operations.shared.paths import repository_root
from search.serialization import canonical_json
from search.web import site_notice

pytestmark = pytest.mark.unit

KUBECTL_FIXTURE = Path(__file__).with_name("notice_kubectl_fixture.py")


class K3sNoticeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        kubeconfig = self.root / "fixture config"
        executable = self.root / "kubectl"
        executable.write_text(
            f"#!{sys.executable}\n" + KUBECTL_FIXTURE.read_text()
        )
        executable.chmod(0o700)
        self.enterContext(patch.dict(os.environ, PATH=str(self.root)))
        self.deploy = self.root / "deployment.json"
        self.deployment = {
            "spec": {
                "template": {
                    "spec": {
                        "volumes": [
                            {
                                "name": "notice",
                                "configMap": {"name": "custom-notice"},
                            }
                        ],
                        "containers": [
                            {
                                "name": "web",
                                "env": [
                                    {
                                        "name": "WEB_PROJECTED_NOTICE_ROOT",
                                        "value": "/run/site-notice",
                                    }
                                ],
                                "volumeMounts": [
                                    {
                                        "name": "notice",
                                        "mountPath": "/run/site-notice",
                                        "readOnly": True,
                                    }
                                ],
                            }
                        ],
                    }
                },
            }
        }
        self.deploy.write_text(json.dumps(self.deployment))
        self.config_map = self.root / "config-map.json"
        self.config_map.write_text('{"data": {"other": "preserved"}}')
        self.calls = self.root / "calls"
        self.failure = self.root / "failure"
        self.failure.touch()
        self.clock = self.enterContext(
            patch.object(site_notice, "datetime", wraps=datetime)
        )
        self.clock.now.return_value = datetime(
            2030, 1, 15, 12, tzinfo=timezone.utc
        )
        self.target = [
            "notice",
            "--kubeconfig",
            str(kubeconfig),
            "--namespace",
            "fixture",
        ]
        self.fields = {
            "start": "2030-01-15T21:30:00+08:00",
            "end": "2030-01-15T22:00:00+08:00",
            "kind": "scheduled",
            "text": "系統更新期間將暫停搜尋。",
        }

    def run_notice(self, action, **overrides):
        args = [*self.target, action]
        if action == "set":
            for key, value in (self.fields | overrides).items():
                args.extend((f"--{key}", value))
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            status = main(args)
        raw = output.getvalue() or errors.getvalue()
        self.assertNotIn("private kubectl error", raw)
        return status, json.loads(raw)

    def assert_calls(self, *commands):
        actual = [
            json.loads(line)[0:2]
            for line in self.calls.read_text().splitlines()
        ]
        self.assertEqual(actual, [command.split() for command in commands])
        self.calls.unlink()

    def test_set_show_expire_and_clear(self):
        self.assertEqual(
            (0, site_notice.report(None)), self.run_notice("show")
        )
        self.assert_calls("get deployment/web", "get configmap/custom-notice")
        status, report = self.run_notice(
            "set", kind="degraded", text="界" * 120
        )
        self.assertEqual(0, status)
        notice = report["notice"]
        self.assertEqual("2030-01-15T13:30:00Z", notice["start"])
        self.assertEqual("2030-01-15T14:00:00Z", notice["end"])
        data = json.loads(self.config_map.read_text())["data"]
        self.assertEqual(canonical_json(notice), data["notice.json"].encode())
        self.assert_calls(
            "get deployment/web", "patch configmap/custom-notice"
        )
        self.assertEqual((0, report), self.run_notice("show"))
        self.clock.now.return_value = datetime(
            2030, 1, 15, 14, tzinfo=timezone.utc
        )
        self.assertEqual(
            (0, site_notice.report(None)), self.run_notice("show")
        )
        self.assert_calls(
            "get deployment/web",
            "get configmap/custom-notice",
            "get deployment/web",
            "get configmap/custom-notice",
        )
        for _ in range(2):
            self.assertEqual(
                (0, site_notice.report(None)), self.run_notice("clear")
            )
            self.assert_calls(
                "get deployment/web", "patch configmap/custom-notice"
            )
        self.assertEqual(
            {"other": "preserved"},
            json.loads(self.config_map.read_text())["data"],
        )

    def test_cli_notice_is_visible_to_the_read_only_projection(self):
        projection = self.root / "projection"
        projection.mkdir()
        mounted = projection / site_notice.FILENAME
        mounted.symlink_to(Path("..data") / site_notice.FILENAME)

        def project_config_map(revision):
            generation = projection / revision
            generation.mkdir()
            data = json.loads(self.config_map.read_text())["data"]
            if site_notice.FILENAME in data:
                (generation / site_notice.FILENAME).write_text(
                    data[site_notice.FILENAME]
                )
            pending = projection / "..data-next"
            pending.symlink_to(revision)
            pending.replace(projection / "..data")

        private = self.root / "private-notice"
        project_config_map("initial")
        self.assertIsNone(
            site_notice.public_notice(private, projected_root=projection)
        )
        status, report = self.run_notice("set")
        self.assertEqual(0, status)
        project_config_map("set")
        self.assertEqual(
            report["notice"],
            site_notice.public_notice(private, projected_root=projection),
        )
        self.assertEqual((0, report), self.run_notice("show"))
        self.assertEqual(
            (0, site_notice.report(None)), self.run_notice("clear")
        )
        project_config_map("cleared")
        self.assertIsNone(
            site_notice.public_notice(private, projected_root=projection)
        )
        self.assert_calls(
            "get deployment/web",
            "patch configmap/custom-notice",
            "get deployment/web",
            "get configmap/custom-notice",
            "get deployment/web",
            "patch configmap/custom-notice",
        )

    def test_show_and_clear_existing_binary_notice(self):
        start = "2030-01-15T13:30:00Z"
        end = "2030-01-15T14:00:00Z"
        notice = self.fields | {"start": start, "end": end}
        self.config_map.write_text(
            json.dumps(
                {
                    "binaryData": {
                        "notice.json": b64encode(
                            canonical_json(notice)
                        ).decode(),
                        "other": "AA==",
                    }
                }
            )
        )
        self.assertEqual(
            (0, site_notice.report(notice)), self.run_notice("show")
        )
        self.assertEqual(
            (0, site_notice.report(None)), self.run_notice("clear")
        )
        self.assertEqual(
            {"other": "AA=="},
            json.loads(self.config_map.read_text())["binaryData"],
        )

    def test_validation_refuses_before_calling_kubectl(self):
        for key, value, code in (
            ("kind", "unknown", "kind"),
            ("end", "2030-01-15T22:00:00", "time"),
            ("end", "2030-02-14T12:00:01Z", "window"),
            ("end", "2030-01-15T11:00:00Z", "window"),
            ("text", "<b>維護</b>", "text"),
            ("text", "界" * 121, "text"),
        ):
            with self.subTest(key=key, value=value):
                status, report = self.run_notice("set", **{key: value})
                self.assertEqual(1, status)
                self.assertEqual(
                    f"site_notice_invalid_{code}", report["error_code"]
                )
        self.assertFalse(self.calls.exists())

    def test_checkout_launcher_selects_the_k3s_notice(self):
        launcher = repository_root() / "scripts/depositarai.py"
        output, errors = io.StringIO(), io.StringIO()
        with (
            patch.object(sys, "argv", [str(launcher), *self.target, "show"]),
            patch.object(sys, "path", list(sys.path)),
            patch.object(sys, "dont_write_bytecode", sys.dont_write_bytecode),
            redirect_stdout(output),
            redirect_stderr(errors),
            self.assertRaises(SystemExit) as exit_result,
        ):
            runpy.run_path(str(launcher), run_name="__main__")
        self.assertEqual(0, exit_result.exception.code)
        self.assertEqual("", errors.getvalue())
        self.assertEqual(
            site_notice.report(None), json.loads(output.getvalue())
        )
        self.assert_calls("get deployment/web", "get configmap/custom-notice")

    def test_only_canonical_notice_errors_expose_a_fixed_code(self):
        from search.operations.deployment import k3s_notice

        class ThirdPartyNoticeError(site_notice.NoticeError):
            pass

        code = "site_notice_k3s_request_failed"
        for error, expected in (
            (site_notice.NoticeError(code), code),
            (site_notice.NoticeError("private details"), None),
            (ThirdPartyNoticeError(code), None),
            (ValueError(code), None),
        ):
            with (
                self.subTest(error=type(error).__name__),
                patch.object(k3s_notice, "command", side_effect=error),
            ):
                status, report = self.run_notice("show")
                self.assertEqual(1, status)
                self.assertEqual("product_operation_failed", report["code"])
                self.assertEqual(type(error).__name__, report["error_type"])
                self.assertFalse(report["active_changed"])
                self.assertEqual(expected, report.get("error_code"))
                self.assertNotIn("private details", json.dumps(report))

    def test_target_requires_complete_k3s_options(self):
        fixture_config = self.target[2]
        for options in (
            ["notice", "show"],
            ["notice", "--kubeconfig", fixture_config, "show"],
            ["notice", "--namespace", "fixture", "show"],
            [*self.target[:-1], "", "show"],
            ["--config", "compose.json", *self.target, "show"],
        ):
            with self.subTest(options=options), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as failure:
                    main(options)
                self.assertEqual(2, failure.exception.code)
        self.assertFalse(self.calls.exists())

    def test_unsupported_web_target_leaves_configmap_alone(self):
        pod = self.deployment["spec"]["template"]["spec"]
        (web,) = pod["containers"]
        (mount,) = web["volumeMounts"]
        for mounts in (
            [],
            [mount | {"subPath": "notice.json"}],
            [mount | {"subPathExpr": "notice.json"}],
            [mount | {"readOnly": False}],
        ):
            with self.subTest(mounts=mounts):
                web["volumeMounts"] = mounts
                self.deploy.write_text(json.dumps(self.deployment))
                status, report = self.run_notice("clear")
                self.assertEqual(1, status)
                self.assertEqual(
                    "site_notice_k3s_target_invalid", report["error_code"]
                )
                self.assert_calls("get deployment/web")

    def test_patch_failure_leaves_previous_notice(self):
        status, before = self.run_notice("set")
        self.assertEqual(0, status)
        self.assert_calls(
            "get deployment/web", "patch configmap/custom-notice"
        )
        self.failure.write_text("patch")
        status, report = self.run_notice("clear")
        self.assertEqual(1, status)
        self.assertEqual(
            "site_notice_k3s_request_failed", report["error_code"]
        )
        self.assert_calls(
            "get deployment/web", "patch configmap/custom-notice"
        )
        self.assertEqual((0, before), self.run_notice("show"))
        self.assert_calls("get deployment/web", "get configmap/custom-notice")
