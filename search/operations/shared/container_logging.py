"""Log rotation for managed Docker services."""


def logging_config():
    return {
        "driver": "local",
        "options": {"max-size": "10m", "max-file": "3"},
    }


def inspect_config():
    config = logging_config()
    return {"Type": config["driver"], "Config": config["options"]}
