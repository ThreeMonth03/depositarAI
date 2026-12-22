"""Load a unittest suite using only the lane's import dependencies."""

import json
import sys
import sysconfig
import unittest

FIRST_PARTY = {"deploy", "scripts", "search", "tests"}


class LaneImports:
    def __init__(self, third_party):
        self.allowed = (
            sys.stdlib_module_names | FIRST_PARTY | set(third_party)
        ) - {"pytest", "_pytest"}

    def find_spec(self, fullname, _path=None, _target=None):
        if fullname.partition(".")[0] not in self.allowed:
            raise ModuleNotFoundError(
                f"Unavailable to this lane: {fullname}", name=fullname
            )


if __name__ == "__main__":
    paths, third_party, names = json.loads(sys.argv[1])
    # Load the platform-specific standard-library build metadata first.
    sysconfig.get_config_vars()
    sys.meta_path.insert(0, LaneImports(third_party))
    sys.path.insert(0, ".")
    sys.path.extend(paths)

    loader = unittest.TestLoader()
    suite = loader.loadTestsFromNames(names)
    if loader.errors:
        raise SystemExit("\n".join(loader.errors))
    if not suite.countTestCases():
        raise SystemExit(f"No unittest cases loaded from {names}")
