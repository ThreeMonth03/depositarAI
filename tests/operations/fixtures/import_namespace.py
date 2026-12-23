"""Import namespace validation with filesystem I/O blocked."""

import os
import sys


def main():
    sys.path.insert(0, sys.argv[1] + "/src")

    def forbidden(*args, **kwargs):
        raise AssertionError("filesystem IO at import")

    os.open = os.stat = os.fstat = forbidden
    from depositarai.operations.shared import namespace

    assert issubclass(namespace.NamespaceError, ValueError)
    loaded = {
        name
        for name in sys.modules
        if name == "depositarai" or name.startswith("depositarai.")
    }
    assert loaded == {
        "depositarai",
        "depositarai.operations",
        "depositarai.operations.shared",
        "depositarai.operations.shared.namespace",
        "depositarai.operations.shared.pinned_directories",
        "depositarai.private_files",
    }, sorted(loaded)


if __name__ == "__main__":
    main()
