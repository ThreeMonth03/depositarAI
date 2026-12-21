"""The extractor admits only verified JARs from its lock."""

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.unit

ROOT = repository_root()
EXTRACTOR = ROOT / "deploy/docker/extractor"
PAYLOAD = b"fixture jar"


@pytest.mark.parametrize(
    ("mode", "status", "transfers", "delays"),
    [
        ("download", 0, 1, []),
        ("cache", 0, 0, []),
        ("stale-cache", 0, 1, []),
        ("checksum", 1, 6, ["1", "2", "4", "8", "16"]),
        ("transfer", 1, 1, []),
    ],
)
def test_jar_installer_verifies_each_candidate(
    tmp_path, monkeypatch, mode, status, transfers, delays
):
    script = shutil.copy(EXTRACTOR / "install-jars.sh", tmp_path)
    lock = tmp_path / "jars.lock"
    url = "https://example.test/library.jar"
    lock.write_text(f"{hashlib.sha256(PAYLOAD).hexdigest()} {url}\n")
    cache = tmp_path / "cache"
    cache.mkdir()
    if mode in {"cache", "stale-cache"}:
        (cache / "library.jar").write_bytes(
            PAYLOAD if mode == "cache" else b"stale"
        )
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("TEST_TRANSFER", mode)
    _stub_commands(tmp_path)

    output = tmp_path / "jars"
    result = subprocess.run(
        ["bash", script, str(output), str(cache)],
        cwd=tmp_path,
        capture_output=True,
        check=False,
    )
    assert result.returncode == status, result.stderr
    assert (tmp_path / "transfers").read_text().splitlines() == [
        url
    ] * transfers
    assert (tmp_path / "delays").read_text().splitlines() == delays
    assert not (output / "library.jar.part").exists()
    final = output / "library.jar"
    if status:
        assert not final.exists()
    else:
        assert final.read_bytes() == PAYLOAD


def _stub_commands(tmp_path):
    stub = Path(__file__).with_name("fixtures") / "install-jars-stub.sh"
    for name in ("curl", "sleep"):
        path = tmp_path / name
        shutil.copyfile(stub, path)
        path.chmod(0o755)
    for name in ("transfers", "delays"):
        (tmp_path / name).touch()
