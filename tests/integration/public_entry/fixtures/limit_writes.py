"""Set the file size limit on the disposable service process."""

import os
import resource
import sys
from pathlib import Path


def main():
    process, limit = sys.argv[1:]
    pids = []
    for path in Path("/proc").iterdir():
        if not path.name.isdecimal():
            continue
        try:
            if (path / "comm").read_text().strip() != process:
                continue
            args = (path / "cmdline").read_bytes().split(b"\0")
            if (
                b"-healthcheck" not in args
                and path.stat().st_uid == os.getuid()
            ):
                pids.append(int(path.name))
        except FileNotFoundError:
            continue
    (pid,) = pids
    _, hard = resource.prlimit(pid, resource.RLIMIT_FSIZE)
    resource.prlimit(pid, resource.RLIMIT_FSIZE, (int(limit), hard))


if __name__ == "__main__":
    main()
