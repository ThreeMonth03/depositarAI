"""Start the release as root, in a systemd unit of its own.

The administrator's kubeconfig controls the whole node. So everything that
runs with it comes from folders that only root can change: a checkout of a
commit on main, and the tools. The unit goes on if the calling shell ends.
"""

import os
import subprocess
import sys
import time
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor

from depositarai.operations.shared.paths import repository_root

from . import outcome
from .commands import Support

UNIT = "depositarai-k3s-release"
REPOSITORY = "https://github.com/ThreeMonth03/depositarAI.git"
KUBECONFIG = "/etc/rancher/k3s/k3s.yaml"
# The download may take 30 minutes and the release 35, plus the checks.
TIME_LIMIT = "80min"
# The unit gets the text, because root must not run a file of another user.
SCRIPT = repository_root() / "scripts/operations/k3s-release-checkout.sh"


def _commit():
    revision = subprocess.run(
        ("git", "rev-parse", "HEAD"), check=True, stdout=subprocess.PIPE
    )
    return revision.stdout.decode().strip()


def unit_command(arguments: Sequence[str]):
    """Build the systemd command that runs the release."""
    images = os.environ.get("K3S_IMAGE_STORE", "/var/lib/rancher/k3s")
    program = (SCRIPT.read_text(), "bash", _commit(), REPOSITORY, *arguments)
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


def _relay(lines: Iterable[bytes]):
    """Keep the journal visible and remember a report from this release."""
    reported = False
    for line in lines:
        sys.stderr.buffer.write(line)
        sys.stderr.buffer.flush()
        if (
            line.startswith(b"depositarAI step=release.")
            and b" outcome=" in line
        ):
            reported = True
    return reported


def main(*arguments: str):
    reported = False
    try:
        status, reported = _launch(arguments)
    except (OSError, subprocess.SubprocessError) as error:
        print(error, file=sys.stderr)
        status = 1
    except KeyboardInterrupt:
        status = 130
    if status and not reported:
        Support("release.launch").report(status)
        if len(arguments) > 1 and arguments[0] != "--pull-only":
            _show_result(status)
    return status


def _show_result(status: int):
    if status == 130:
        print(
            "Result: the release goes on without this shell, if it had begun. "
            "See docs/guide/operations/release.md#if-your-shell-was-closed.",
            file=sys.stderr,
        )
        return
    outcome.show("release.launch", status)


def _launch(arguments: Sequence[str]):
    unit = unit_command(arguments)
    # A unit of its own, because sudo doesn't let us stop its command.
    follow = ("sudo", "systemd-run", "--quiet", "--collect", "--pipe")
    follow = (*follow, f"--unit={UNIT}-log", "journalctl", "--quiet")
    follow = (*follow, "--follow", "--no-tail", "--output=cat")
    follow = (*follow, f"--unit={UNIT}", f"--since=@{int(time.time())}")
    # Drain the journal while the unit runs, even for a long release.
    with (
        subprocess.Popen(
            follow, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE
        ) as journal,
        ThreadPoolExecutor(max_workers=1) as reader,
    ):
        assert journal.stdout is not None
        report = reader.submit(_relay, journal.stdout)
        try:
            result = subprocess.run(unit, check=False, stderr=subprocess.PIPE)
            time.sleep(1)  # The journal can still hold the last lines.
        finally:
            stop = ("sudo", "systemctl", "stop", f"{UNIT}-log")
            subprocess.run(stop, check=False)
        direct = _relay(result.stderr.splitlines(keepends=True))
        return result.returncode, report.result() or direct


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
