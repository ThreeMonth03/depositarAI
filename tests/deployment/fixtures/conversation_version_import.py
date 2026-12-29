"""Check the contract version and what its module imports."""

import importlib
import sys


def main():
    sys.path.insert(0, sys.argv[1] + "/src")
    module = importlib.import_module("depositarai.transport.version")
    assert type(module.CONVERSATION_CONTRACT_VERSION) is int
    loaded = {
        name for name in sys.modules if name.partition(".")[0] == "depositarai"
    }
    assert loaded == {
        "depositarai",
        "depositarai.transport",
        "depositarai.transport.version",
    }, sorted(loaded)


if __name__ == "__main__":
    main()
