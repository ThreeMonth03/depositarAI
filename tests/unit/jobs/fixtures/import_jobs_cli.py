import importlib.abc
import sys


def main():
    sys.path.insert(0, sys.argv[1])

    class BlockArchive(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            if fullname == "search.operations.jobs.archive":
                raise AssertionError("unexpected archival import")

    sys.meta_path.insert(0, BlockArchive())
    importlib.import_module("search.operations.jobs.cli")

    assert "search.operations.jobs.archive" not in sys.modules


if __name__ == "__main__":
    main()
