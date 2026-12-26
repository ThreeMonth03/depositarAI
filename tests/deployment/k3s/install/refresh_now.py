"""Run the nightly refresh now, and with shorter waits.

  python -m tests.deployment.k3s.install.refresh_now SETTINGS

It is the refresh of the installed site. Only its start and its times are not
those of a real night, which takes 70 minutes until the searches move.
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path


def main(settings):
    # As its service does it, which gives nobody else a right to its files
    os.umask(0o077)
    # As the command of the timer does it, before the modules load
    os.environ.update(json.loads(Path(settings).read_bytes())["environment"])
    from depositarai.operations.deployment.refresh import export, run, timing

    now = datetime.now(timezone.utc)
    timing.start_on = export.start_on = lambda _day: now
    timing.PREPARE_BUDGET = timedelta(minutes=10)
    timing.PROMOTE_AFTER = timedelta(minutes=0)
    timing.PROMOTE_BEFORE = timedelta(minutes=15)
    return run.main([settings, "--record-scheduled-result"])


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
