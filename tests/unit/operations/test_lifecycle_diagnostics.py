"""Closed lifecycle and gateway codes reach the CLI failure report."""

from __future__ import annotations

import ast
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from search.operations import cli, lifecycle, lifecycle_errors
from search.operations.deployment.gateway import (
    activation,
    preparation,
    recovery,
    switch,
)

ROOT = Path(__file__).resolve().parents[3]


def _literal_codes(path, error, prefix):
    """Every closed code a gateway module can raise.

    Codes reach ``error`` through ``_require``/``_same`` with a literal suffix,
    the default suffix of ``_same``, or a direct literal fallback.
    """
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    codes = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_same":
            codes.add(prefix + node.args.defaults[0].value)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in {"_require", "_same"}:
                codes.update(
                    prefix + argument.value
                    for argument in node.args[1:]
                    if isinstance(argument, ast.Constant)
                )
            elif node.func.id == error:
                codes.update(
                    argument.value
                    for argument in node.args
                    if isinstance(argument, ast.Constant)
                )
    return codes


class ClosedCodeInventoryTests(unittest.TestCase):
    def test_gateway_code_sets_cover_every_raised_literal(self):
        for path, error, prefix, codes in (
            (
                "search/operations/deployment/gateway/preparation.py",
                "GatewayError",
                "gateway_",
                preparation.ERROR_CODES,
            ),
            (
                "search/operations/deployment/gateway/activation.py",
                "GatewayActivationError",
                "gateway_activation_",
                activation.ERROR_CODES,
            ),
            (
                "search/operations/deployment/gateway/switch.py",
                "SwitchError",
                "gateway_switch_",
                switch.OWN_CODES,
            ),
            (
                "search/operations/deployment/gateway/recovery.py",
                "RecoveryError",
                "gateway_switch_",
                recovery.OWN_CODES,
            ),
        ):
            with self.subTest(path=path):
                self.assertEqual(codes, _literal_codes(path, error, prefix))

    def test_retention_codes_are_every_literal_it_names(self):
        from search.operations.deployment.images import retention

        tree = ast.parse(
            (
                ROOT / "search/operations/deployment/images/retention.py"
            ).read_text(encoding="utf-8")
        )
        named = {
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant)
            and type(node.value) is str
            and node.value.startswith("image_retention_")
            and node.value != "image_retention_"
        }
        self.assertEqual(retention.ERROR_CODES, named)

    def test_lifecycle_codes_cover_every_raised_literal(self):
        tree = ast.parse(
            (ROOT / "search/operations/lifecycle.py").read_text(
                encoding="utf-8"
            )
        )
        raised = set()
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Raise)
                and isinstance(node.exc, ast.Call)
                and isinstance(node.exc.func, ast.Name)
                and node.exc.func.id == "ProductLifecycleError"
                and isinstance(node.exc.args[0], ast.Constant)
            ):
                raised.add(node.exc.args[0].value)
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "_compatible_candidate"
            ):
                # The compatibility guard raises its caller's literal code.
                raised.add(node.args[2].value)
        self.assertEqual(lifecycle_errors.ERROR_CODES, raised)
        # Plain ValueError would lose its code at the CLI boundary.
        self.assertFalse(
            [
                node.lineno
                for node in ast.walk(tree)
                if isinstance(node, ast.Raise)
                and isinstance(node.exc, ast.Call)
                and isinstance(node.exc.func, ast.Name)
                and node.exc.func.id == "ValueError"
            ]
        )


class FailureReportTests(unittest.TestCase):
    def run_error(self, command, error):
        output, errors = io.StringIO(), io.StringIO()
        with (
            patch.object(cli, "_runtime_report", side_effect=error),
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            result = cli.main(["--config", "/unused/product.json", command])
        self.assertEqual(1, result)
        self.assertEqual("", output.getvalue())
        return json.loads(errors.getvalue())

    def test_gateway_codes_are_reported_for_gateway_commands(self):
        for command in ("prepare-gateway", "activate-gateway", "up-private"):
            for error in (
                preparation.GatewayError(
                    "gateway_partial_state_recovery_required"
                ),
                activation.GatewayActivationError(
                    "gateway_activation_existing_active_not_adopted"
                ),
            ):
                with self.subTest(command=command, error=error):
                    self.assertEqual(
                        {
                            "schema_version": 1,
                            "status": "failed",
                            "code": "product_operation_failed",
                            "error_type": type(error).__name__,
                            "active_changed": False,
                            "error_code": error.args[0],
                        },
                        self.run_error(command, error),
                    )

    def test_switch_codes_are_reported_for_the_switch_only(self):
        for code in (
            "gateway_switch_journal_open",
            "gateway_switch_open",
            "gateway_activation_http_probe_invalid",
            "gateway_probe_runtime_failed",
            "release_peer_profile_incompatible",
        ):
            with self.subTest(code=code):
                report = self.run_error(
                    "switch-gateway", switch.SwitchError(code)
                )
                self.assertEqual(code, report["error_code"])
                self.assertEqual("SwitchError", report["error_type"])
                self.assertFalse(report["active_changed"])
        report = self.run_error(
            "switch-gateway", switch.SwitchError("private-detail")
        )
        self.assertNotIn("error_code", report)
        report = self.run_error(
            "activate-gateway",
            switch.SwitchError("gateway_switch_journal_open"),
        )
        self.assertNotIn("error_code", report)

    def test_recovery_codes_are_reported_for_the_switch_only(self):
        for code in (
            "gateway_switch_journal_changed",
            "gateway_switch_probe_unresolved",
            "gateway_switch_receipt_unmatched",
            "gateway_switch_standby_changed",
            "gateway_probe_runtime_failed",
            "release_peer_records_invalid",
        ):
            with self.subTest(code=code):
                report = self.run_error(
                    "switch-gateway", recovery.RecoveryError(code)
                )
                self.assertEqual(code, report["error_code"])
                self.assertEqual("RecoveryError", report["error_type"])
        for command, code in (
            ("switch-gateway", "private-detail"),
            ("stop-gateway", "gateway_switch_journal_changed"),
        ):
            with self.subTest(command=command):
                report = self.run_error(command, recovery.RecoveryError(code))
                self.assertNotIn("error_code", report)

    def test_switch_check_reports_only_allowlisted_diagnostics(self):
        for error in (
            switch.SwitchError("private-detail", at=switch.SwitchCheck.STOP),
            switch.SwitchError("gateway_switch_failed", at="private-detail"),
        ):
            with self.subTest(error=error):
                report = self.run_error("switch-gateway", error)
                self.assertNotIn("failed_step", report)
                self.assertNotIn("failed_check", report)
                self.assertNotIn("private-detail", json.dumps(report))

    def test_lifecycle_codes_are_reported(self):
        for code in (
            "product_release_candidate_source_changed",
            "product_gateway_candidate_source_changed",
        ):
            with self.subTest(code=code):
                report = self.run_error(
                    "start-release", lifecycle.ProductLifecycleError(code)
                )
                self.assertEqual(code, report["error_code"])
                self.assertEqual("ProductLifecycleError", report["error_type"])

    def test_teardown_codes_are_reported(self):
        from search.operations.deployment import teardown

        for command, code in (
            ("stop-release", "teardown_release_routed"),
            ("stop-inference", "teardown_inference_clients_attached"),
            ("stop-gateway", "teardown_gateway_absent"),
            ("retire-receipts", "teardown_receipt_recovery_required"),
        ):
            with self.subTest(command=command):
                arguments = {
                    "stop-release": ["--release", "release-x"],
                    "stop-inference": ["--inference", "inference-x"],
                }.get(command, [])
                output, errors = io.StringIO(), io.StringIO()
                with (
                    patch.object(
                        cli,
                        "_runtime_report",
                        side_effect=teardown.TeardownError(code),
                    ),
                    redirect_stdout(output),
                    redirect_stderr(errors),
                ):
                    result = cli.main(
                        ["--config", "/unused/product.json", command]
                        + arguments
                    )
                self.assertEqual(1, result)
                self.assertEqual(
                    code, json.loads(errors.getvalue())["error_code"]
                )

    def test_stop_catalog_reports_its_codes_only_for_itself(self):
        from search.operations.deployment import catalog_stop

        for code in sorted(catalog_stop.ERROR_CODES):
            for command, arguments, reported in (
                ("stop-catalog", ["--catalog", "slot-x"], True),
                ("stop-release", ["--release", "release-x"], False),
            ):
                with self.subTest(code=code, command=command):
                    errors = io.StringIO()
                    with (
                        patch.object(
                            cli,
                            "_runtime_report",
                            side_effect=catalog_stop.CatalogStopError(code),
                        ),
                        redirect_stdout(io.StringIO()),
                        redirect_stderr(errors),
                    ):
                        result = cli.main(
                            ["--config", "/unused/product.json", command]
                            + arguments
                        )
                    self.assertEqual(1, result)
                    report = json.loads(errors.getvalue())
                    self.assertEqual(reported, "error_code" in report)
                    self.assertEqual(code, report.get("error_code", code))

    def test_retire_images_reports_retention_codes(self):
        from search.operations.deployment.images import retention

        for code in sorted(retention.ERROR_CODES):
            with self.subTest(code=code):
                report = self.run_error(
                    "retire-images", retention.RetentionError(code)
                )
                self.assertEqual(code, report["error_code"])
                self.assertEqual("RetentionError", report["error_type"])
                self.assertNotIn(
                    "error_code",
                    self.run_error(
                        "build-images", retention.RetentionError(code)
                    ),
                )
        report = self.run_error(
            "retire-images", retention.RetentionError("/private/state")
        )
        self.assertNotIn("error_code", report)
        self.assertNotIn("/private/", json.dumps(report))

    def test_stop_commands_dispatch_their_slot_arguments(self):
        from search.operations import config as product_config

        config = object()
        for command, function, flag, expected in (
            (
                "stop-release",
                "stop_release",
                "--release",
                {"slot": "slot-name", "end_rollback": False},
            ),
            (
                "stop-release",
                "stop_release",
                "--release slot-name --end-rollback",
                {"slot": "slot-name", "end_rollback": True},
            ),
            (
                "stop-inference",
                "stop_inference",
                "--inference",
                {"slot": "slot-name"},
            ),
            (
                "stop-catalog",
                "stop_catalog",
                "--catalog",
                {"slot": "slot-name"},
            ),
            ("stop-gateway", "stop_gateway", None, {}),
            ("retire-receipts", "retire_receipts", None, {}),
            ("retire-images", "retire_images", None, {}),
        ):
            with self.subTest(command=command, flag=flag):
                argv = ["--config", "/private/product.json", command]
                if flag is not None and " " in flag:
                    argv += flag.split()
                elif flag is not None:
                    argv += [flag, "slot-name"]
                output = io.StringIO()
                with (
                    patch.object(
                        product_config, "load_config", return_value=config
                    ),
                    patch.object(
                        lifecycle, function, return_value={"status": "ok"}
                    ) as action,
                    redirect_stdout(output),
                ):
                    self.assertEqual(0, cli.main(argv))
                action.assert_called_once_with(config, **expected)

    def test_switch_gateway_dispatches_resume_or_abort(self):
        from search.operations import config as product_config

        config = object()
        for flags, recover in (
            ([], None),
            (["--resume"], "resume"),
            (["--abort"], "abort"),
        ):
            with self.subTest(recover=recover):
                with (
                    patch.object(
                        product_config, "load_config", return_value=config
                    ),
                    patch.object(
                        lifecycle,
                        "switch_gateway",
                        return_value={"status": "ok"},
                    ) as action,
                    redirect_stdout(io.StringIO()),
                ):
                    argv = ["--config", "/private/product.json"]
                    self.assertEqual(
                        0, cli.main([*argv, "switch-gateway", *flags])
                    )
                action.assert_called_once_with(config, recover=recover)
        with (
            patch.object(lifecycle, "switch_gateway") as action,
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            cli.main(
                [
                    "--config",
                    "/private/product.json",
                    "switch-gateway",
                    "--resume",
                    "--abort",
                ]
            )
        action.assert_not_called()

    def test_untrusted_codes_types_and_commands_stay_closed(self):
        class Subclass(preparation.GatewayError):
            pass

        for command, error in (
            ("prepare-gateway", preparation.GatewayError("/private/path")),
            ("prepare-gateway", Subclass("gateway_state_changed")),
            (
                "start-release",
                preparation.GatewayError("gateway_route_invalid"),
            ),
            (
                "prepare-gateway",
                preparation.GatewayError("gateway_route_invalid", "extra"),
            ),
            (
                "start-release",
                lifecycle.ProductLifecycleError("product_secret_detail"),
            ),
            ("start-release", ValueError("product_candidate_invalid")),
        ):
            with self.subTest(command=command, error=error):
                report = self.run_error(command, error)
                self.assertNotIn("error_code", report)
                self.assertNotIn("/private/path", json.dumps(report))


if __name__ == "__main__":
    unittest.main()
