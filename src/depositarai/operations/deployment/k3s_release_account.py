"""Start the release in a systemd unit of the refresh account.

Only root may read the administrator's kubeconfig, and only the refresh
account may change the refresh record. So systemd lends the file to a unit of
that account. The account can change its own checkout and tools, so nothing in
them runs as root. The unit goes on if the calling shell ends.
"""

import os
import subprocess
import sys
import time

UNIT = "depositarai-k3s-release"
REPOSITORY = "https://github.com/ThreeMonth03/depositarAI.git"
KUBECONFIG = "/etc/rancher/k3s/k3s.yaml"
LOCK_HELD = 75
# The download may take 30 minutes and the release 35, plus the checks.
TIME_LIMIT = "80min"
IN_CHECKOUT = """\
[ -d ~/releases/"$1" ] || git clone --quiet "$2" ~/releases/"$1"
cd ~/releases/"$1"
git fetch --quiet; git checkout --quiet --detach "$1"
export PATH=~/release-tools/bin:/usr/local/bin:/usr/bin
KUBECONFIG=$CREDENTIALS_DIRECTORY/kubeconfig exec "${@:3}"
"""


def output(*command):
    result = subprocess.run(command, check=True, stdout=subprocess.PIPE)
    return result.stdout.decode().strip()


def unit_command(refresh_root, arguments):
    """Build the systemd command that runs the release as the account."""
    account = output("sudo", "stat", "--format=%U", "--", refresh_root)
    images = os.environ.get("K3S_IMAGE_STORE", "/var/lib/rancher/k3s")
    release = ("bash", "scripts/operations/k3s-release.sh", *arguments)
    if arguments[0] != "--pull-only":
        lock = ("flock", "--timeout=20", f"--conflict-exit-code={LOCK_HELD}")
        release = (*lock, refresh_root, *release)
    commit = output("git", "rev-parse", "HEAD")
    program = (IN_CHECKOUT, "bash", commit, REPOSITORY, *release)
    return [
        *("sudo", "systemd-run", "--quiet", "--collect", "--wait"),
        f"--unit={UNIT}",
        f"--uid={account}",
        "--property=UMask=0077",
        f"--property=RuntimeMaxSec={TIME_LIMIT}",
        f"--property=LoadCredential=kubeconfig:{KUBECONFIG}",
        f"--setenv=K3S_IMAGE_STORE={images}",
        "--setenv=LANG=C.UTF-8",
        *("/bin/bash", "-ec"),
        # systemd turns two dollar signs into one.
        *(argument.replace("$", "$$") for argument in program),
    ]


def main(refresh_root, *arguments):
    unit = unit_command(refresh_root, arguments)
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
    if status == LOCK_HELD:
        return f"The refresh probably runs: {refresh_root} stays locked."
    return status


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
