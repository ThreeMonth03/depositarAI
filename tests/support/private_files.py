"""Files read by tests of private settings and credentials."""

from pathlib import Path


def private_text(path: Path, text: str) -> Path:
    path.write_text(text)
    path.chmod(0o600)
    return path
