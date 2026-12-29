"""Read the folder with the agents, tools and steps of the operator."""

import json
import stat
import subprocess
import sys
from difflib import get_close_matches
from pathlib import Path

from depositarai.operations.deployment.install import inputs
from depositarai.operations.deployment.release.commands import _require
from depositarai.operations.shared.agent_files import check_size, read_files

SETTINGS = "extensions.yaml"
FLOW = "flow.yaml"


def warn_about_names(folder: Path):
    """Warn about likely spelling mistakes, leaving other files alone."""
    for path in sorted(folder.iterdir()):
        name = path.name
        if name in (SETTINGS, FLOW) or not path.is_file():
            continue
        if path.suffix.lower() not in (".yaml", ".yml"):
            continue
        match = get_close_matches(name.lower(), (SETTINGS, FLOW), 1, 0.85)
        if match:
            print(
                f"Warning: {name} is unused. Did you mean {match[0]}?",
                file=sys.stderr,
            )


def read(
    folder: str | Path | None, *, literal: bool = False, quiet: bool = False
):
    """Return the Secret, the services and the lists supplied by the site.

    :param literal: the site has no answer model, so only its steps can run
    :raises ValueError: if a mistake would stop the search API later
    """
    if not folder:
        return {}, {}, set()
    # `install --help` works without the tools of the release.
    import yaml

    folder = Path(folder)
    for path in (folder, *folder.glob("*")):
        # This account runs the files, and it may change the whole site.
        _require(
            not (path.exists() and path.stat().st_mode & stat.S_IWOTH),
            f"every account of this machine may change {path}",
        )
    files = read_files(folder)
    file = folder / SETTINGS
    script = inputs.ROOT / "scripts/depositarai.py"
    ended = subprocess.run(
        [sys.executable, "-B", script, "agents", "check", file],
        check=False,
        stdout=subprocess.PIPE if quiet else None,
    )
    if quiet and ended.returncode:
        print(ended.stdout.decode(errors="replace"), file=sys.stderr, end="")
    _require(not ended.returncode, "agents check found the mistakes above")
    settings = yaml.safe_load(files[SETTINGS])
    _require(
        not (literal and (settings.get("agents") or settings.get("services"))),
        "With models.answer: null, no agent can answer. Write only {} into "
        "extensions.yaml. Your search steps in flow.yaml can stay.",
    )
    files["extensions.json"] = json.dumps(settings).encode()
    check_size(files)
    services = {
        name: {
            "address": service["address"],
            "keySecret": service.get("keySecret") or "",
        }
        for name, service in settings.get("services", {}).items()
    }
    overrides = set(yaml.safe_load(files[FLOW])) if FLOW in files else set()
    return {"agents": inputs.secret("agents", files)}, services, overrides
