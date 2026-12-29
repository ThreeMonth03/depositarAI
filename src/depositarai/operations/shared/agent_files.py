"""Read the folder with the agents, tools and steps that go to a site."""

import re
from collections.abc import Mapping
from pathlib import Path

# Kubernetes takes 1 MiB, and base64 makes the files a third larger.
MAX_BYTES = 500_000


def _require(condition: object, message: str):
    if not condition:
        raise ValueError(message)


def check_size(files: Mapping[str, bytes]):
    _require(
        sum(map(len, files.values())) <= MAX_BYTES,
        f"the files of the agents have more than {MAX_BYTES} bytes",
    )


def read_files(folder: Path):
    """Return the content of each file that the site gets.

    :raises ValueError: if a file can't go there
    """
    files: dict[str, bytes] = {}
    for path in (folder, *sorted(folder.glob("*"))):
        _require(
            not path.is_symlink(),
            f"{path} is a link. Copy what it leads to",
        )
        if path == folder or path.name.startswith("."):
            continue
        if path.name == "__pycache__":
            continue
        _require(
            path.is_file() and re.fullmatch(r"[A-Za-z0-9_.-]+", path.name),
            f"{path} can't go to the site with the agents",
        )
        files[path.name] = path.read_bytes()
    check_size(files)
    return files
