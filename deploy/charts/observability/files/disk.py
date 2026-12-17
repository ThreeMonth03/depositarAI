"""Verify a bounded volume and let Loki compact oldest data under pressure."""

import hashlib
import os
import sys
import time
from pathlib import Path

GIB = 1024**3
MINIMUM_RETENTION_HOURS = 24
COMPACTION_INTERVAL = 15 * 60


def usage(path, quota):
    stats = os.statvfs(path)
    total = stats.f_frsize * stats.f_blocks
    if not 0 < total <= quota:
        raise ValueError("the mounted filesystem exceeds its storage budget")
    free = stats.f_frsize * stats.f_bavail
    return 1 - free / total


def verify_database(path, expected):
    with open(path, "rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != expected:
        raise ValueError("country database digest mismatch")


def current_policy(path, default):
    if not path.exists():
        return default
    duration = path.read_text(encoding="ascii").split()[-1]
    return min(default, max(MINIMUM_RETENTION_HOURS, int(duration[:-1])))


def policy(path, hours):
    temp = path.with_suffix(".tmp")
    temp.write_text(
        f"overrides:\n  fake:\n    retention_period: {hours}h\n",
        encoding="ascii",
    )
    temp.replace(path)


def next_retention(default, current, fraction):
    if fraction < 0.55:
        return default
    if fraction < 0.70:
        return current
    return max(MINIMUM_RETENTION_HOURS, current // 2)


def run(mount, quota, days):
    path = mount / "runtime" / "overrides.yaml"
    current = current_policy(path, days * 24)
    while True:
        fraction = usage(mount, quota)
        updated = next_retention(days * 24, current, fraction)
        if updated != current or not path.exists():
            policy(path, updated)
            current = updated
        time.sleep(COMPACTION_INTERVAL)


def main():
    action, mount, budget, *duration = sys.argv[1:]
    path = Path(mount)
    if action == "geoip":
        verify_database(path, budget)
        return
    quota = int(budget) * GIB
    usage(path, quota)
    if action == "init" and duration:
        (path / "runtime").mkdir(exist_ok=True)
        target = path / "runtime" / "overrides.yaml"
        default = int(duration[0]) * 24
        policy(target, current_policy(target, default))
    if action == "watch":
        run(path, quota, int(duration[0]))


if __name__ == "__main__":
    main()
