"""Import metadata storage without its orchestrators."""

import sys
from importlib import import_module


def main():
    sys.path.insert(0, sys.argv[1])
    import_module("search.operations.metadata.storage")
    for namespace in (
        "search.operations.metadata.sync",
        "search.operations.catalog",
        "search.operations.lifecycle",
        "search.operations.deployment",
    ):
        assert not any(
            name == namespace or name.startswith(namespace + ".")
            for name in sys.modules
        ), namespace
    print("metadata storage imports independently")


if __name__ == "__main__":
    main()
