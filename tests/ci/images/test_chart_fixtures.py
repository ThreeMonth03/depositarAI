"""Check that the chart checks see every template."""

import subprocess
import sys
from pathlib import Path
from shutil import which

import pytest

from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()


@pytest.mark.skipif(not which("helm"), reason="requires the pinned Helm tool")
@pytest.mark.parametrize(
    ("chart", "name"),
    [
        ("deploy/charts/observability", "observability"),
        ("deploy/k3s/chart", "depositarai-shadow"),
    ],
)
def test_each_template_has_a_rendered_fixture(tmp_path, chart, name):
    script = "scripts/ci/images/render-chart-fixtures.sh"
    subprocess.run(
        ["bash", script, "helm", tmp_path, "--yaml"], cwd=ROOT, check=True
    )
    rendered = "".join(p.read_text() for p in Path(tmp_path).glob("*.yaml"))
    for template in (ROOT / chart / "templates").rglob("*.y*ml"):
        relative = template.relative_to(ROOT / chart)
        assert f"# Source: {name}/{relative}\n" in rendered


def test_a_repeated_key_inside_a_configmap_is_found(tmp_path):
    (tmp_path / "rendered.yaml").write_text(
        "kind: ConfigMap\nmetadata: {name: example}\ndata:\n"
        "  settings.yaml: |\n    port: 10\n    port: 20\n"
    )
    module = "scripts.ci.source.lint_chart_config_yaml"
    result = subprocess.run(
        [sys.executable, "-B", "-m", module, tmp_path],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "rendered.yaml:example:settings.yaml:2:1" in result.stdout
