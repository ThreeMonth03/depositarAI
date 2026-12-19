"""Check the version and import set of a conversation contract module."""

import importlib
import sys


def main():
    root, module, *allowed = sys.argv[1:]
    sys.path.insert(0, root)
    version = importlib.import_module(module).CONVERSATION_CONTRACT_VERSION
    assert type(version) is int
    assert version == 18
    loaded = {
        name for name in sys.modules if name.partition(".")[0] == "search"
    }
    assert loaded == set(allowed), sorted(loaded)


if __name__ == "__main__":
    main()
