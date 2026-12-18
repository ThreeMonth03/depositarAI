import subprocess
import sys


def main():
    sys.path.insert(0, sys.argv[1])

    def forbidden_process(*args, **kwargs):
        raise AssertionError("runtime client import started a process")

    subprocess.Popen = forbidden_process
    from search.operations.deployment import runtime_docker

    client = runtime_docker.Docker(
        "/private-client",
        lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0, b"", b""),
    )
    assert runtime_docker.project_inventory(client, "private-project") == (
        [],
        set(),
    )
    assert runtime_docker.project_inventories(client, ["private-project"]) == {
        "private-project": ([], set())
    }
    for name in (
        "search.operations.deployment.inference",
        "search.operations.deployment.release",
        "search.operations.deployment.gateway",
        "search.operations.deployment.gateway.activation",
        "search.operations.deployment.inference_runtime",
        "search.operations.deployment.gpu",
        "search.operations.models.preparation",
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
    assert runtime_docker.MAX_COMMANDS == 64


if __name__ == "__main__":
    main()
