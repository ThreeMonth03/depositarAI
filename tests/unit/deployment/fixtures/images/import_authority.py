import subprocess
import sys


def main():
    sys.path.insert(0, sys.argv[1])

    def forbidden_process(*args, **kwargs):
        raise AssertionError("image authority import started a process")

    subprocess.Popen = forbidden_process
    from search.operations.deployment.images import (
        authority as image_authority,
    )
    from search.operations.deployment.runtime_docker import InferenceError

    assert image_authority.InferenceError is InferenceError
    for name in (
        "search.operations.deployment.inference",
        "search.operations.deployment.release",
        "search.operations.deployment.gateway",
        "search.operations.deployment.gateway.activation",
        "search.operations.deployment.payload",
        "search.operations.deployment.inference_runtime",
        "search.operations.deployment.gpu",
        "search.operations.doctor",
        "search.reranker.model",
        "search.operations.models.preparation",
        "search.api",
        "torch",
        "fastapi",
        "django",
        "rest_framework",
        "adrf",
        "pydantic",
    ):
        assert not any(
            loaded == name or loaded.startswith(name + ".")
            for loaded in sys.modules
        ), name


if __name__ == "__main__":
    main()
