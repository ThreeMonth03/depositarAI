import contextlib
import importlib.abc
import io
import json
import sys
from unittest.mock import patch


def main():
    sys.path.insert(0, sys.argv[1])
    blocked = (
        "search.operations.deployment.inference",
        "search.operations.deployment.release",
        "search.operations.deployment.gateway",
        "search.operations.deployment.gpu",
        "torch",
        "django",
        "rest_framework",
        "adrf",
        "pydantic",
    )

    class BlockImports(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            if any(
                fullname == name or fullname.startswith(name + ".")
                for name in blocked
            ):
                raise AssertionError("unnecessary runtime dependency")

    sys.meta_path.insert(0, BlockImports())
    from search.operations import cli
    from search.operations.deployment import runtime_docker

    def forbidden_process(*args, **kwargs):
        raise AssertionError("CLI diagnostic started a process")

    output, errors = io.StringIO(), io.StringIO()
    with (
        patch("subprocess.Popen", forbidden_process),
        patch.object(
            cli,
            "_runtime_report",
            side_effect=runtime_docker.InferenceError(
                "inference_command_timeout"
            ),
        ),
        contextlib.redirect_stdout(output),
        contextlib.redirect_stderr(errors),
    ):
        code = cli.main(
            ["--config", "/unused/product.json", "start-inference"]
        )
    assert code == 1 and not output.getvalue()
    report = json.loads(errors.getvalue())
    assert report["error_code"] == "inference_command_timeout"
    assert not any(name in sys.modules for name in blocked)
    print(json.dumps(report))


if __name__ == "__main__":
    main()
