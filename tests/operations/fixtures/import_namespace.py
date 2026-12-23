"""Import namespace validation with filesystem I/O blocked."""

import os
import sys


def main():
    sys.path.insert(0, sys.argv[1])

    def forbidden(*args, **kwargs):
        raise AssertionError("filesystem IO at import")

    os.open = os.stat = os.fstat = forbidden
    from search.operations.shared import namespace

    assert issubclass(namespace.NamespaceError, ValueError)
    loaded = {
        name
        for name in sys.modules
        if name == "search" or name.startswith("search.")
    }
    assert loaded == {
        "search",
        "search.operations",
        "search.operations.shared",
        "search.operations.shared.namespace",
        "search.operations.shared.pinned_directories",
        "search.private_files",
    }, sorted(loaded)


if __name__ == "__main__":
    main()
