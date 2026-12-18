"""Report bind path metadata without reading its contents."""

import stat
import sys
from pathlib import Path


def classify(source: str) -> str:
    path = Path(source)
    try:
        if str(path.resolve(strict=True)) != source:
            return "alias"
        mode = path.lstat().st_mode
        return "ok" if stat.S_ISREG(mode) or stat.S_ISDIR(mode) else "special"
    except (OSError, RuntimeError):
        return "unverified"


if __name__ == "__main__":
    print(classify(sys.argv[1]))
