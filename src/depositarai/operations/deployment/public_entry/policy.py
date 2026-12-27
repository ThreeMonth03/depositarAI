"""Shared public-entry routes, quotas and mode settings."""

from __future__ import annotations

from dataclasses import dataclass

# The mode selector is mounted read-only in both deployment runtimes.
MODE_MOUNT = "/etc/depositar-public-entry-mode"
MODE_OPEN_FILE = MODE_MOUNT + "/current/open"
SUMMARY_MODE_FILE = MODE_MOUNT + "/current/summary"
MAINTENANCE_CODE = "public_entry_maintenance"
MAINTENANCE_MARKER = b'data-public-entry-mode="maintenance"'

# These APIs require a challenge and advertise only POST on a local 405.
# Starting a session also needs a challenge, but has other methods.
POST_ONLY_APIS = ("turn", "overview", "interactions")

# Requests per second and burst of one address, for each public page and for
# the files of all pages. One page takes about ten files at once.
PAGE_LIMIT = {"rate": 3, "burst": 12}
FILE_LIMIT = {"rate": 20, "burst": 120}

QUOTA_DEFAULTS = {
    "quota_per_guest": 20,
    "quota_per_network": 60,
    "quota_global": 300,
    "quota_window_seconds": 3600,
    "session_per_guest": 10,
    "session_per_network": 40,
    "session_global": 1000,
    "session_window_seconds": 3600,
}


@dataclass(frozen=True)
class EntryQuotas:
    """Quota ceilings and windows supplied by a validated entry profile."""

    quota_per_guest: int = QUOTA_DEFAULTS["quota_per_guest"]
    quota_per_network: int = QUOTA_DEFAULTS["quota_per_network"]
    quota_global: int = QUOTA_DEFAULTS["quota_global"]
    quota_window_seconds: int = QUOTA_DEFAULTS["quota_window_seconds"]
    quota_guest_window_seconds: int | None = None
    quota_network_window_seconds: int | None = None
    quota_global_window_seconds: int | None = None
    session_per_guest: int = QUOTA_DEFAULTS["session_per_guest"]
    session_per_network: int = QUOTA_DEFAULTS["session_per_network"]
    session_global: int = QUOTA_DEFAULTS["session_global"]
    session_window_seconds: int = QUOTA_DEFAULTS["session_window_seconds"]
    tightened_quotas: dict[str, int] | None = None
