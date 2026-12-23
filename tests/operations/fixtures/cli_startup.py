"""Exercise native CLI import boundaries in an isolated interpreter."""

import contextlib
import io
import json
import runpy
import sys
from importlib import import_module
from pathlib import Path


def loaded_search_modules():
    return sorted(
        name
        for name in sys.modules
        if name == "depositarai" or name.startswith("depositarai.")
    )


def import_cli():
    import_module("depositarai.operations.cli")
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


def unhandled_error(metadata):
    output, errors = io.StringIO(), io.StringIO()
    from depositarai.catalog.errors import CatalogError
    from depositarai.operations import cli, config, lifecycle

    reads = []

    class UnhandledError(RuntimeError):
        @property
        def __class__(self):
            reads.append("class")
            if metadata == "raising":
                raise AssertionError("private-class-fixture")
            return {
                "ordinary": UnhandledError,
                "standard": ValueError,
                "catalog": CatalogError,
            }[metadata]

    config.load_config = lambda *args, **kwargs: object()

    def fail(*args, **kwargs):
        raise UnhandledError("private-error-fixture")

    lifecycle.sync_metadata = fail
    with (
        contextlib.redirect_stdout(output),
        contextlib.redirect_stderr(errors),
    ):
        try:
            cli.main(["--config", "/unused/product.json", "sync"])
        except UnhandledError:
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
    from depositarai.operations import cli, config, lifecycle

    class Metadata(str):
        def __eq__(self, other):
            raise AssertionError("private-metadata-fixture")

    class ForeignError(ValueError):
        pass

    ForeignError.__module__ = {
        "hostile": Metadata("depositarai.operations.catalog.policy"),
        "list": ["depositarai.operations.catalog.policy"],
        "none": None,
        "forged": "depositarai.operations.catalog.policy",
    }[metadata]
    config.load_config = lambda *args, **kwargs: object()

    def fail(*args, **kwargs):
        raise ForeignError("catalog_vector_inputs_changed")

    lifecycle.sync_metadata = fail
    with (
        contextlib.redirect_stdout(output),
        contextlib.redirect_stderr(errors),
    ):
        code = cli.main(["--config", "/unused/product.json", "sync"])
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
    "unhandled_error": unhandled_error,
    "foreign_error": foreign_error,
}


if __name__ == "__main__":
    root, scenario, *arguments = sys.argv[1:]
    ROOT = Path(root)
    sys.path.insert(0, str(ROOT / "src"))
    LAUNCHER = str(ROOT / "scripts/depositarai.py")
    SCENARIOS[scenario](*arguments)
