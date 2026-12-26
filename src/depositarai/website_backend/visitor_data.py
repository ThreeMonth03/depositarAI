"""What the pages for visitors have to know about this site.

Some settings decide whether a sentence of "Data and privacy" or "Help" is
true. The pages ask for them, because their own default would be wrong on
another site.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from depositarai.environment import ONE_LINE, OWN
from depositarai.serialization import strict_json

# The monitoring release writes this file, and Kubernetes keeps it current.
MONITORING_FILE = Path("/run/monitoring/records.json")
MAX_BYTES = 1024
EMAIL = re.compile(
    r"[A-Za-z0-9_+-]+(?:\.[A-Za-z0-9_+-]+)*@"
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
    r"[A-Za-z]{2,63}"
)


@dataclass(frozen=True)
class Operator:
    """Who runs the site, and where people can write to."""

    name: str
    email: str

    def __post_init__(self):
        if not ONE_LINE.fullmatch(self.name):
            raise ValueError(
                "WEB_OPERATOR_NAME: expected 1 to 120 characters on one line"
            )
        if not EMAIL.fullmatch(self.email):
            raise ValueError("WEB_OPERATOR_EMAIL: expected an e-mail address")


def read_operator(environment: Mapping[str, str]):
    name = environment.get("WEB_OPERATOR_NAME", "")
    email = environment.get("WEB_OPERATOR_EMAIL", "")
    return Operator(name, email) if name or email else None


def read_services(environment: Mapping[str, str]):
    """Return what the reply says about the services outside.

    It names one for each language model, or None for a model of this site.
    Without a setting for each, the reply says nothing, so that the page
    doesn't claim that no question leaves the site. Only the summary needs
    none, because the answer model then writes it.
    """
    if switch(environment, "WEB_LITERAL_SEARCH"):
        return {}
    providers = {}
    roles = ["answer", "scope"]
    if "WEB_SUMMARY_PROVIDER" in environment:
        roles.append("summary")
    for role in roles:
        variable = f"WEB_{role.upper()}_PROVIDER"
        provider = environment.get(variable, "")
        if provider and not ONE_LINE.fullmatch(provider):
            raise ValueError(
                f"{variable}: expected 1 to 120 characters on one line"
            )
        providers[role] = provider
    if not all(providers.values()):
        return {}
    return {
        "ai_services": {
            role: None if provider == OWN else provider
            for role, provider in providers.items()
        }
    }


# Remove after 2027-03-31: older launchers supply these variables.
OLD_SWITCHES = {
    "WEB_MONITORING_KEEPS_LOGS": "WEB_MONITORING",
    "WEB_CATALOG_DOWNLOAD": "WEB_CATALOG_FILE",
}


def switch(environment: Mapping[str, str], name: str, default: str = "0"):
    old = OLD_SWITCHES.get(name)
    if old and old in environment:
        default = environment[old]
        if name in environment and environment[name] != default:
            raise ValueError(f"{name} and {old} disagree")
    value = environment.get(name, default)
    if value not in {"0", "1"}:
        raise ValueError(f"{name}: expected 0 or 1")
    return value == "1"


def read_features(environment: Mapping[str, str]):
    """Return what the reply says if the site lacks one of the features."""
    features = {
        "ai_summary": switch(environment, "WEB_AI_SUMMARY", "1"),
        "catalog_file": switch(environment, "WEB_CATALOG_DOWNLOAD", "1"),
        "public_entry": switch(environment, "WEB_PUBLIC_ENTRY", "1"),
        "sharing": switch(environment, "WEB_SHARING", "1"),
    }
    if switch(environment, "WEB_LITERAL_SEARCH"):
        # No judgment clears the words for a shared record.
        features.update(literal_search=True, ai_summary=False, sharing=False)
    return {} if all(features.values()) else {"features": features}


def _monitoring_values(values: object):
    """Read only the public fields, with the same strict types as the page."""
    if not isinstance(values, dict):
        return None
    days = {
        name: values.get(name)
        for name in ("questions_days", "access_days", "metrics_days")
    }
    if any(type(day) is not int or day < 1 for day in days.values()):
        return None
    countries = values.get("countries")
    if type(countries) is not bool:
        return None
    return {**days, "countries": countries}


def _monitoring(path: Path, data: bytes | None):
    try:
        if data is None:
            with path.open("rb") as handle:
                data = handle.read(MAX_BYTES + 1)
        return _monitoring_values(strict_json(data))
    except (OSError, ValueError, RecursionError):
        return None


@dataclass(frozen=True)
class RecordSettings:
    """What the logs of this site contain, and for how long they stay."""

    # The words of a question stay as they were typed, beside the masked ones.
    raw_questions: bool = False
    # The entry logs the network address and the browser of each request.
    addresses: bool = False
    # False means that somebody said that no monitoring keeps these logs.
    monitoring: bool = True
    monitoring_file: Path = MONITORING_FILE

    @classmethod
    def from_environment(cls, environment: Mapping[str, str]):
        return cls(
            raw_questions=switch(environment, "DEPOSITAR_APP_EVENTS_RAW_TEXT"),
            addresses=switch(environment, "WEB_ENTRY_KEEPS_ADDRESSES"),
            monitoring=switch(environment, "WEB_MONITORING_KEEPS_LOGS", "1"),
        )

    def public(self, data: bytes | None = None):
        """Leave ``monitoring`` out if it is on but hasn't said its days.

        Logs exist then, so the page must not say that there are none.
        """
        value = {
            "raw_questions": self.raw_questions,
            "addresses": self.addresses,
        }
        if not self.monitoring:
            return {**value, "monitoring": None}
        found = _monitoring(self.monitoring_file, data)
        return value if found is None else {**value, "monitoring": found}
