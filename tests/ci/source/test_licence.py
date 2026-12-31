"""Our code has one licence, and each place that names it says the same."""

import hashlib
import json

import pytest
import tomllib
import yaml

from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()
LICENCE = "AGPL-3.0-or-later"
CHARTS = ("deploy/k3s/chart", "deploy/charts/observability")


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


def named():
    """Read the licence from each file that has a field for it."""
    yield "pyproject.toml", tomllib.loads(read("pyproject.toml"))["project"]
    yield "web/package.json", json.loads(read("web/package.json"))
    lock = json.loads(read("web/package-lock.json"))
    yield "web/package-lock.json", lock["packages"][""]
    guide = read("skills/ckan-catalog/SKILL.md").split("---\n")[1]
    yield "SKILL.md", yaml.safe_load(guide)
    yield "CITATION.cff", yaml.safe_load(read("CITATION.cff"))
    for chart in CHARTS:
        notes = yaml.safe_load(read(f"{chart}/Chart.yaml"))["annotations"]
        yield chart, {"license": notes["artifacthub.io/license"]}


def test_every_place_names_the_same_licence():
    assert {name: fields["license"] for name, fields in named()} == {
        name: LICENCE for name, _ in named()
    }


@pytest.mark.parametrize(
    "path",
    (
        "CONTRIBUTING.md",
        "scripts/ci/images/build-scan-image.sh",
        "skills/ckan-catalog/catalog.py",
    ),
)
def test_a_text_names_the_licence(path):
    assert LICENCE in read(path)


def test_the_text_is_that_of_the_free_software_foundation():
    # The checksum of https://www.gnu.org/licenses/agpl-3.0.txt.
    digest = hashlib.sha256((ROOT / "LICENSE").read_bytes()).hexdigest()
    assert digest == (
        "0d96a4ff68ad6d4b6f1f30f713b18d5184912ba8dd389f86aa7710db079abcb0"
    )
