"""Import metadata storage without its orchestrators."""

import sys
from importlib import import_module


def main():
    sys.path.insert(0, sys.argv[1] + "/src")
    import_module("depositarai.operations.metadata_sync.storage")
    for namespace in (
        "depositarai.operations.metadata_sync.sync",
        "depositarai.operations.catalog",
        "depositarai.operations.metadata_sync.stage_catalog",
        "depositarai.operations.deployment",
    ):
        assert not any(
            name == namespace or name.startswith(namespace + ".")
            for name in sys.modules
        ), namespace
    print("metadata storage imports independently")


if __name__ == "__main__":
    main()
