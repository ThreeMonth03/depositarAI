"""Log rotation for managed Docker services."""

JOURNAL_LOGGING = {"driver": "journald", "options": {"tag": "{{.Name}}"}}
LEGACY_LOGGING = {
    "driver": "json-file",
    "options": {"max-size": "5m", "max-file": "3"},
}
EDGE_LEGACY_LOGGING = {
    "driver": "json-file",
    "options": {"max-size": "5m", "max-file": "2"},
}
PREDECESSOR_LOGGING = (LEGACY_LOGGING, JOURNAL_LOGGING)
EDGE_PREDECESSORS = (EDGE_LEGACY_LOGGING, JOURNAL_LOGGING)


def logging_config():
    return {
        "driver": "local",
        "options": {"max-size": "10m", "max-file": "3"},
    }


def inspect_config(config=None):
    if config is None:
        config = logging_config()
    return {"Type": config["driver"], "Config": config.get("options", {})}


def preserve_legacy_logging(compose, sealed):
    """Render the verified predecessor policy for comparison with its seal."""
    for role, service in compose["services"].items():
        previous = sealed["services"].get(role, {}).get("logging")
        if (
            service.get("logging") == logging_config()
            and previous in PREDECESSOR_LOGGING
        ):
            service["logging"] = previous
