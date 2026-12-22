"""Render the CPU-only website configuration used by the test jobs."""

import json
import os
import subprocess

from search.operations.shared.paths import repository_root

ROOT = repository_root()

FIXTURE = ROOT / "tests/fixtures/website"
WEBSITE_ENV = FIXTURE / "website.env"
INTRANET_ENV = FIXTURE / "intranet.env"


def render_website(*overlays, intranet=False, **inputs):
    """Render the selected fixture without inheriting operator settings."""
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("WEB_", "SEARCH_API_", "COMPOSE_"))
        and key != "SOURCE_REVISION"
    }
    arguments = ["docker", "compose", "--project-directory", str(ROOT)]
    if intranet:
        arguments += ["--project-name", "depositar-search-intranet"]
    arguments += [
        "--env-file",
        str(INTRANET_ENV if intranet else WEBSITE_ENV),
        "-f",
        str(FIXTURE / "compose.yaml"),
    ]
    for name in overlays:
        arguments += ["-f", str(FIXTURE / f"compose.{name}.yaml")]
    return json.loads(
        subprocess.check_output(
            [*arguments, "config", "--format", "json"],
            cwd=ROOT,
            env={**environment, **inputs},
        )
    )


if __name__ == "__main__":
    print(json.dumps(render_website()))
