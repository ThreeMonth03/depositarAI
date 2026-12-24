"""Read and lock the k3s refresh journal shared by refresh and release."""

import os
import pwd
from contextlib import contextmanager
from datetime import datetime, time, timezone

from depositarai import private_io
from depositarai.serialization import strict_json

NAMESPACE = os.environ.get("SITE_NAMESPACE", "depositarai-shadow")
API = "conversation-api"
SLOT = "depositarai-catalog-slot"
STATE = "refresh.json"
MAX_BYTES = 32768
# The timer in deploy/systemd starts the refresh at this time, in UTC. The
# code counts all other times of the refresh from it, and the tests compare it
# with the timer and with the maintenance window in the handbook.
START = time(19, 30)


def start_on(day):
    """Return the time at which the refresh starts on that day."""
    return datetime.combine(day, START, timezone.utc)


@contextmanager
def as_owner(root):
    """Let root act as the refresh account while it uses that account's files.

    So no path or link from the account reaches more than the account itself.
    Callers still check every value, because the account may write anything.
    Another user, or the account itself, only keeps its own rights.
    """
    if os.geteuid() != 0:
        yield
        return
    account = pwd.getpwuid(os.lstat(root).st_uid)
    groups, home = os.getgroups(), os.environ["HOME"]
    try:
        os.initgroups(account.pw_name, account.pw_gid)
        os.setegid(account.pw_gid)
        os.seteuid(account.pw_uid)
        os.environ["HOME"] = account.pw_dir
        yield
    finally:
        os.environ["HOME"] = home
        os.seteuid(0)
        os.setegid(0)
        os.setgroups(groups)


def read_record(fd):
    """Read an existing private journal under the opened refresh root."""
    return strict_json(
        private_io.read_file(fd, STATE, mode=0o600, max_bytes=MAX_BYTES)
    )
