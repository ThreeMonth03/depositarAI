"""Report application modules and foreign imports from a fresh interpreter."""

import importlib
import json
import sys
import sysconfig
from pathlib import Path


def origin_of(name, module):
    origin = getattr(getattr(module, "__spec__", None), "origin", None)
    # Python 3.9 typing.io and typing.re have their parent's origin.
    if origin is None and "." in name:
        parent = sys.modules.get(name.partition(".")[0])
        origin = getattr(getattr(parent, "__spec__", None), "origin", None)
    return origin


def is_foreign(origin, stdlib):
    if origin in ("built-in", "frozen"):
        return False
    if origin is None:
        return True
    path = Path(origin).resolve()
    return bool(
        {"site-packages", "dist-packages"}.intersection(path.parts)
    ) or (not any(path.is_relative_to(root) for root in stdlib))


def main():
    root, module = sys.argv[1:]
    sys.path.insert(0, root + "/src")
    importlib.import_module(module)
    stdlib = {
        Path(sysconfig.get_path(key)).resolve()
        for key in ("stdlib", "platstdlib")
    }
    loaded = sorted(
        name for name in sys.modules if name.partition(".")[0] == "depositarai"
    )
    foreign = [
        name
        for name, item in sys.modules.items()
        if name != "__main__"
        and name.partition(".")[0] != "depositarai"
        and is_foreign(origin_of(name, item), stdlib)
    ]
    print(json.dumps({"loaded": loaded, "foreign": foreign}))


if __name__ == "__main__":
    main()
