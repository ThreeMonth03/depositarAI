import subprocess
import sys


def main():
    sys.path.insert(0, sys.argv[1])

    def forbidden(*args, **kwargs):
        raise AssertionError("catalog command import started a process")

    subprocess.Popen = forbidden
    subprocess.run = forbidden
    from search.operations.catalog import commands

    for name in (
        "search.operations.catalog.backend",
        "search.operations.catalog.execution",
        "search.operations.catalog.runtime",
        "search.operations.catalog.volumes",
        "search.operations.catalog.vectors",
        "search.catalog",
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
    assert commands.MAX_OUTPUT_BYTES == 4 * 1024**2


if __name__ == "__main__":
    main()
