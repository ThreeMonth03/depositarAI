"""Collect pytest tests with packages absent from the API image blocked."""

import sys
from importlib.metadata import packages_distributions

from packaging.utils import canonicalize_name


class BlockImports:
    def __init__(self, modules: set[str]):
        self.modules = modules

    def find_spec(self, fullname: str, *_args: object) -> None:
        if fullname.partition(".")[0] in self.modules:
            raise ModuleNotFoundError(
                f"No module named {fullname!r}", name=fullname
            )


def collect(blocked: str, arguments: list[str]) -> int:
    distributions = set(blocked.split(","))
    modules = {
        name
        for name, owners in packages_distributions().items()
        if distributions.intersection(map(canonicalize_name, owners))
    }
    assert not modules.intersection(sys.modules), (
        "Blocked package already loaded"
    )
    sys.meta_path.insert(0, BlockImports(modules))

    import pytest

    return pytest.main(arguments)


if __name__ == "__main__":
    sys.exit(collect(sys.argv[1], sys.argv[2:]))
