"""Start the release as root, in a systemd unit of its own.

The administrator's kubeconfig controls the whole node. So everything that
runs with it comes from folders that only root can change: a checkout of a
commit on main, and the tools. The unit goes on if the calling shell ends.
"""

import os
import subprocess
import sys
import time
from collections.abc import Sequence

from depositarai.operations.shared.paths import repository_root

from .commands import Support

UNIT = "depositarai-k3s-release"
REPOSITORY = "https://github.com/ThreeMonth03/depositarAI.git"
KUBECONFIG = "/etc/rancher/k3s/k3s.yaml"
# The download may take 30 minutes and the release 35, plus the checks.
TIME_LIMIT = "80min"
# The unit gets the text, because root must not run a file of another user.
SCRIPT = repository_root() / "scripts/operations/k3s-release-checkout.sh"


def unit_command(arguments: Sequence[str]):
    """Build the systemd command that runs the release."""
    images = os.environ.get("K3S_IMAGE_STORE", "/var/lib/rancher/k3s")
    revision = subprocess.run(
        ("git", "rev-parse", "HEAD"), check=True, stdout=subprocess.PIPE
    )
    commit = revision.stdout.decode().strip()
    program = (SCRIPT.read_text(), "bash", commit, REPOSITORY, *arguments)
    return [
        *("sudo", "systemd-run", "--quiet", "--collect", "--wait"),
        f"--unit={UNIT}",
        "--uid=root",  # This also sets HOME.
        "--property=StateDirectory=depositarai-release",
        f"--property=RuntimeMaxSec={TIME_LIMIT}",
        f"--setenv=KUBECONFIG={KUBECONFIG}",
        f"--setenv=K3S_IMAGE_STORE={images}",
        "--setenv=LANG=C.UTF-8",
        *("/bin/bash", "-c"),
        # systemd turns two dollar signs into one.
        *(argument.replace("$", "$$") for argument in program),
    ]


def main(*arguments: str):
    try:
        status = _launch(arguments)
    except (OSError, subprocess.SubprocessError) as error:
        print(error, file=sys.stderr)
        status = 1
    except KeyboardInterrupt:
        status = 130
    if status:
        Support("release.launch").report(status)
    return status


def _launch(arguments: Sequence[str]):
    unit = unit_command(arguments)
    # A unit of its own, because sudo doesn't let us stop its command.
    follow = ("sudo", "systemd-run", "--quiet", "--collect", "--pipe")
    follow = (*follow, f"--unit={UNIT}-log", "journalctl", "--quiet")
    follow = (*follow, "--follow", "--no-tail", "--output=cat")
    follow = (*follow, f"--unit={UNIT}", f"--since=@{int(time.time())}")
    with subprocess.Popen(follow, stdin=subprocess.DEVNULL):
        try:
            status = subprocess.run(unit, check=False).returncode
            time.sleep(1)  # The journal can still hold the last lines.
        finally:
            stop = ("sudo", "systemctl", "stop", f"{UNIT}-log")
            subprocess.run(stop, check=False)
    return status


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
