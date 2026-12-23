"""Read the versions that scripts/ci/install/tools.env sets."""

import subprocess

from depositarai.operations.shared.paths import repository_root


def tool_versions():
    script = 'set -a; . "$1"; env -0'
    file = repository_root() / "scripts/ci/install/tools.env"
    values = subprocess.check_output(
        ["env", "-i", "bash", "-c", script, "bash", file], text=True
    )
    return dict(value.split("=", 1) for value in values.split("\0")[:-1])
