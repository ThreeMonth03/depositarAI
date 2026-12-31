"""Compare the wheel of the package with the tracked files.

setuptools adds Python files by itself. pyproject.toml names every other file,
so that a local file in the source folder stays out of the wheel.
"""

import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import depositarai
from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()
PACKAGE = Path(depositarai.__file__).parent


def test_wheel_contains_exactly_the_tracked_package_files(tmp_path):
    inputs = ("pyproject.toml", "README.md", "LICENSE", PACKAGE)
    names = subprocess.check_output(
        ["git", "ls-files", "-z", "--", *inputs],
        cwd=ROOT,
        text=True,
    )
    # Build from a copy, because setuptools writes into the source folder.
    checkout = tmp_path / "checkout"
    expected = set()
    for name in names.rstrip("\0").split("\0"):
        source, copy = ROOT / name, checkout / name
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, copy)
        # A README beside data names its sources and their licences.
        guide = source.suffix == ".md" and not name.endswith("_data/README.md")
        if source.is_relative_to(PACKAGE) and not guide:
            expected.add(source.relative_to(PACKAGE.parent).as_posix())
            copy.with_name("local.json").write_text("{}")
    subprocess.run(
        [sys.executable, "-m", "pip", "wheel", "--no-index", "--no-deps"]
        + ["--no-build-isolation", "--wheel-dir", tmp_path, checkout],
        check=True,
        timeout=60,
    )
    (wheel,) = tmp_path.glob("*.whl")
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
    packed = {name for name in names if ".dist-info/" not in name}
    assert packed == expected, "Name data files in pyproject.toml"
    assert any(name.endswith(".dist-info/licenses/LICENSE") for name in names)
