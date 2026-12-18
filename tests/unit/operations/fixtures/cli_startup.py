"""Exercise native CLI import boundaries in an isolated interpreter."""

import contextlib
import importlib.abc
import io
import json
import os
import runpy
import sys
from importlib import import_module
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[4]
LAUNCHER = str(ROOT / "scripts/depositarai.py")


class BlockImports(importlib.abc.MetaPathFinder):
    def __init__(self, names):
        self.names = names

    def find_spec(self, fullname, path=None, target=None):
        if any(
            fullname == name or fullname.startswith(name + ".")
            for name in self.names
        ):
            raise AssertionError("unexpected dependency: " + fullname)


def loaded_search_modules():
    return sorted(
        name
        for name in sys.modules
        if name == "search" or name.startswith("search.")
    )


def import_cli():
    import_module("search.operations.cli")
    print(json.dumps(loaded_search_modules()))


def launcher_help(*arguments):
    output, errors = io.StringIO(), io.StringIO()
    sys.argv = [LAUNCHER, *arguments]
    with (
        contextlib.redirect_stdout(output),
        contextlib.redirect_stderr(errors),
    ):
        try:
            runpy.run_path(LAUNCHER, run_name="__main__")
        except SystemExit as error:
            code = error.code
    print(
        json.dumps(
            {
                "code": code,
                "out": output.getvalue(),
                "err": errors.getvalue(),
                "loaded": loaded_search_modules(),
            }
        )
    )


def import_launcher():
    namespace = runpy.run_path(LAUNCHER, run_name="launcher_probe")
    exposed = sorted(
        name
        for name in ("main", "parser", "load_config", "lifecycle")
        if name in namespace
    )
    loaded = loaded_search_modules()
    print(json.dumps({"exposed": exposed, "loaded": loaded}))


def report_dispatch(main, arguments, calls):
    output, errors = io.StringIO(), io.StringIO()
    with (
        contextlib.redirect_stdout(output),
        contextlib.redirect_stderr(errors),
    ):
        code = main(arguments)
    print(
        json.dumps(
            {
                "code": code,
                "out": json.loads(output.getvalue()),
                "err": errors.getvalue(),
                "calls": calls,
            }
        )
    )


def doctor_dispatch():
    sys.meta_path.insert(
        0,
        BlockImports(
            (
                "search.operations.lifecycle",
                "search.operations.deployment",
                "search.operations.catalog",
                "search.catalog",
                "search.api",
                "search.planning",
            )
        ),
    )
    from search.operations import cli, config, doctor

    marker, calls = object(), []

    def load(path, *, repo_root, inspect_tls):
        assert path == Path("/unused/product.json") and repo_root == ROOT
        assert inspect_tls is False
        return marker

    def diagnose(
        value, *, repo_root, deep_verify, vm_tls_dir, vm_local_tls_dir
    ):
        assert value is marker and repo_root == ROOT and deep_verify is True
        assert vm_tls_dir is None
        assert vm_local_tls_dir is None
        calls.append("doctor")
        return {"status": "ready"}

    config.load_config, doctor.run_doctor = load, diagnose
    report_dispatch(
        cli.main,
        ["--config", "/unused/product.json", "doctor", "--deep"],
        calls,
    )


def prepare_entry_dispatch():
    sys.meta_path.insert(
        0,
        BlockImports(
            (
                "search.operations.lifecycle",
                "search.operations.deployment.public_entry.updates",
                "search.operations.deployment.public_entry.preflight",
                "search.operations.deployment.payload.restore",
                "search.operations.catalog",
                "search.catalog",
                "search.api",
            )
        ),
    )
    from search.operations import cli
    from search.operations.deployment.public_entry import host

    calls = []

    def prepare(config, release, image, frontend):
        assert config == Path("/unused/entry.json")
        assert (
            release == Path("/unused/release.json")
            and image == "image-fixture"
        )
        assert frontend == "frontend-image-fixture"
        calls.append("prepare")
        return {"status": "prepared"}

    host.prepare_public_entry = prepare
    report_dispatch(
        cli.main,
        [
            "prepare-public-entry",
            "--entry-config",
            "/unused/entry.json",
            "--release-compose",
            "/unused/release.json",
            "--web-image",
            "image-fixture",
            "--web-nginx-image",
            "frontend-image-fixture",
        ],
        calls,
    )


def up_private_dispatch():
    sys.meta_path.insert(
        0,
        BlockImports(
            ("search.operations.deployment", "search.api", "search.planning")
        ),
    )
    from search.operations import cli, config, lifecycle

    marker, calls = object(), []

    def load(path, *, repo_root):
        assert path == Path("/unused/product.json") and repo_root == ROOT
        calls.append("config")
        return marker

    def up(value, **kwargs):
        assert value is marker
        assert kwargs == {
            "snapshot": Path("/unused/metadata.jsonl.gz"),
            "force": True,
            "max_passes": 3,
            "wall_seconds": 4800,
            "catalog_revision": "a" * 40,
        }
        calls.append("up-private")
        return {"status": "gateway_active", "active_changed": True}

    def forbidden(*args, **kwargs):
        raise AssertionError("CLI must not implement the deployment steps")

    config.load_config, lifecycle.up_private = load, up
    lifecycle.stage_catalog = forbidden
    report_dispatch(
        cli.main,
        [
            "--config",
            "/unused/product.json",
            "up-private",
            "--snapshot",
            "/unused/metadata.jsonl.gz",
            "--force",
            "--max-passes",
            "3",
            "--wall-seconds",
            "4800",
            "--catalog-revision",
            "a" * 40,
        ],
        calls,
    )


def up_private_defaults():
    from search.operations import cli, config, lifecycle

    marker, calls = object(), []
    config.load_config = lambda *args, **kwargs: marker

    def up(value, **kwargs):
        assert value is marker
        assert kwargs == {
            "snapshot": None,
            "force": False,
            "max_passes": 16,
            "wall_seconds": 7200,
        }
        calls.append("up-private")
        return {
            "operation": "up-private",
            "status": "checkpoint",
            "active_changed": False,
            "staging_only": True,
        }

    lifecycle.up_private = up
    report_dispatch(
        cli.main, ["--config", "/unused/product.json", "up-private"], calls
    )


def up_private_failure(kind):
    output, errors = io.StringIO(), io.StringIO()
    from search.operations import cli, config, doctor, lifecycle

    class Derived(lifecycle.UpPrivateError):
        pass

    Derived.__module__ = lifecycle.UpPrivateError.__module__
    exception = Derived if kind == "subclass" else lifecycle.UpPrivateError
    detail = (
        "private-secret-fixture"
        if kind == "private"
        else "product_private_existing_activation"
    )
    config.load_config = lambda *args, **kwargs: object()

    def fail(*args, **kwargs):
        raise exception(detail)

    lifecycle.up_private = doctor.run_doctor = fail
    command = "doctor" if kind == "other_command" else "up-private"
    with (
        contextlib.redirect_stdout(output),
        contextlib.redirect_stderr(errors),
    ):
        code = cli.main(["--config", "/unused/product.json", command])
    print(
        json.dumps(
            {
                "code": code,
                "out": output.getvalue(),
                "err": json.loads(errors.getvalue()),
            }
        )
    )


def unhandled_error(metadata):
    output, errors = io.StringIO(), io.StringIO()
    from search.catalog.errors import CatalogError
    from search.operations import cli, config, doctor

    reads = []

    class Unhandled(RuntimeError):
        @property
        def __class__(self):
            reads.append("class")
            if metadata == "raising":
                raise AssertionError("private-class-fixture")
            return {
                "ordinary": Unhandled,
                "standard": ValueError,
                "catalog": CatalogError,
            }[metadata]

    config.load_config = lambda *args, **kwargs: object()

    def fail(*args, **kwargs):
        raise Unhandled("private-error-fixture")

    doctor.run_doctor = fail
    with (
        contextlib.redirect_stdout(output),
        contextlib.redirect_stderr(errors),
    ):
        try:
            cli.main(["--config", "/unused/product.json", "doctor"])
        except Unhandled:
            raised = True
        else:
            raised = False
    print(
        json.dumps(
            {
                "raised": raised,
                "out": output.getvalue(),
                "err": errors.getvalue(),
                "metadata_reads": reads,
            }
        )
    )


def foreign_error(metadata):
    output, errors = io.StringIO(), io.StringIO()
    from search.operations import cli, config, doctor

    class Metadata(str):
        def __eq__(self, other):
            raise AssertionError("private-metadata-fixture")

    class Foreign(ValueError):
        pass

    Foreign.__module__ = {
        "hostile": Metadata("search.operations.catalog.policy"),
        "list": ["search.operations.catalog.policy"],
        "none": None,
        "forged": "search.operations.catalog.policy",
    }[metadata]
    config.load_config = lambda *args, **kwargs: object()

    def fail(*args, **kwargs):
        raise Foreign("catalog_runtime_not_healthy")

    doctor.run_doctor = fail
    with (
        contextlib.redirect_stdout(output),
        contextlib.redirect_stderr(errors),
    ):
        code = cli.main(["--config", "/unused/product.json", "doctor"])
    print(
        json.dumps(
            {
                "code": code,
                "out": output.getvalue(),
                "err": json.loads(errors.getvalue()),
            }
        )
    )


def provider_help(*arguments):
    sys.meta_path.insert(
        0,
        BlockImports(
            (
                "site",
                "torch",
                "transformers",
                "django",
                "search.api",
                "search.planning",
                "search.catalog",
                "search.operations.config",
                "search.operations.deployment.provider",
            )
        ),
    )
    launcher_help(*arguments)


def provider_dispatch(command, status):
    output, errors = io.StringIO(), io.StringIO()
    sys.meta_path.insert(
        0,
        BlockImports(
            (
                "search.operations.config",
                "search.operations.lifecycle",
                "search.api",
                "search.planning",
                "search.catalog",
            )
        ),
    )
    from search.operations import cli
    from search.operations.deployment.provider import adoption, runtime

    calls = []
    expected = {"schema_version": 1, "status": status, "epoch": 1}

    def adopt(config, bootstrap, *, expected_bootstrap_sha256):
        assert config == Path("/unused/provider-control.json")
        assert bootstrap == Path("/unused/bootstrap.json")
        assert expected_bootstrap_sha256 == "a" * 64
        calls.append("adopt")
        return expected

    def check(config):
        assert config == Path("/unused/provider-control.json")
        calls.append("check")
        return expected

    adoption.adopt_running = adopt
    runtime.verify_provider = check
    arguments = [command, "--control-config", "/unused/provider-control.json"]
    if command == "adopt-backend-provider":
        arguments += [
            "--bootstrap",
            "/unused/bootstrap.json",
            "--expected-bootstrap-sha256",
            "a" * 64,
        ]
    with (
        patch.object(cli, "_runtime_report", side_effect=AssertionError("IO")),
        patch.object(Path, "open", side_effect=AssertionError("IO")),
        patch.object(os, "open", side_effect=AssertionError("IO")),
        contextlib.redirect_stdout(output),
        contextlib.redirect_stderr(errors),
    ):
        code = cli.main(arguments)
    print(
        json.dumps(
            {
                "code": code,
                "calls": calls,
                "out": json.loads(output.getvalue()),
                "lines": output.getvalue().count("\n"),
                "err": errors.getvalue(),
            }
        )
    )


def provider_failure(command, kind):
    output, errors = io.StringIO(), io.StringIO()
    from search.operations import cli
    from search.operations.deployment.provider import (
        adoption,
        contract,
        runtime,
    )

    class Derived(contract.ProviderError):
        pass

    Derived.__module__ = contract.__name__
    Foreign = type(
        "ProviderError", (ValueError,), {"__module__": contract.__name__}
    )
    error_type = {
        "allowed": contract.ProviderError,
        "private": contract.ProviderError,
        "subclass": Derived,
        "foreign": Foreign,
    }[kind]
    detail = (
        "/unused/control-private-canary"
        if kind == "private"
        else "shared_backend_provider_busy"
    )

    def fail(*args, **kwargs):
        raise error_type(detail)

    adoption.adopt_running = runtime.verify_provider = fail
    arguments = [command, "--control-config", "/unused/provider-control.json"]
    if command == "adopt-backend-provider":
        arguments += [
            "--bootstrap",
            "/unused/bootstrap",
            "--expected-bootstrap-sha256",
            "a" * 64,
        ]
    with (
        contextlib.redirect_stdout(output),
        contextlib.redirect_stderr(errors),
    ):
        code = cli.main(arguments)
    print(
        json.dumps(
            {
                "code": code,
                "out": output.getvalue(),
                "err": json.loads(errors.getvalue()),
            }
        )
    )


SCENARIOS = {
    "import_cli": import_cli,
    "launcher_help": launcher_help,
    "import_launcher": import_launcher,
    "doctor_dispatch": doctor_dispatch,
    "prepare_entry_dispatch": prepare_entry_dispatch,
    "up_private_dispatch": up_private_dispatch,
    "up_private_defaults": up_private_defaults,
    "up_private_failure": up_private_failure,
    "unhandled_error": unhandled_error,
    "foreign_error": foreign_error,
    "provider_help": provider_help,
    "provider_dispatch": provider_dispatch,
    "provider_failure": provider_failure,
}


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    scenario, *arguments = sys.argv[1:]
    SCENARIOS[scenario](*arguments)
