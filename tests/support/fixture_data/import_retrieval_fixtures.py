import importlib
import sys


def main():
    sys.path[:0] = [sys.argv[1], sys.argv[1] + "/src"]
    importlib.import_module("tests.support.dataset_fixtures")
    assert not any(
        name.startswith("tests.")
        and name.rsplit(".", 1)[-1].startswith("test_")
        for name in sys.modules
    ), "test suite imported by fixtures"
    for package in (
        "fastapi",
        "django",
        "rest_framework",
        "adrf",
        "starlette",
        "httpx",
        "pydantic",
    ):
        assert not any(
            name.partition(".")[0] == package for name in sys.modules
        ), "HTTP dependency imported by fixtures"
    print("shared fixtures import independently")


if __name__ == "__main__":
    main()
