import importlib
import sys


def main():
    sys.path.insert(0, sys.argv[1])
    for name in ("fixtures", "web_support", "web_fixture"):
        importlib.import_module("search.tests." + name)
    assert not any(
        name.startswith("search.tests.test_") for name in sys.modules
    ), "test suite imported by HTTP fixtures"
    assert "tests.support.asgi_client" not in sys.modules
    print("HTTP fixtures import independently")


if __name__ == "__main__":
    main()
