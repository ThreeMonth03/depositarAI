import importlib
import sys


def main():
    sys.path[:0] = [sys.argv[1], sys.argv[1] + "/src"]
    for name in ("dataset_fixtures", "web_support", "web_fixture"):
        importlib.import_module("tests.support." + name)
    assert not any(
        name.startswith("tests.")
        and name.rsplit(".", 1)[-1].startswith("test_")
        for name in sys.modules
    ), "test suite imported by HTTP fixtures"
    assert "tests.support.asgi_client" not in sys.modules
    print("HTTP fixtures import independently")


if __name__ == "__main__":
    main()
