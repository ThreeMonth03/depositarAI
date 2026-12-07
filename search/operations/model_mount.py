"""Pure Compose and Docker inspect policy for model subpath mounts."""

from pathlib import Path

from search.operations.config import MODEL_VOLUME_NAME


def compose_mount(name, role, target):
    return {
        "type": "volume",
        "source": name,
        "target": target,
        "read_only": True,
        "volume": {"nocopy": True, "subpath": f"cache/models/{role}"},
    }


def compose_volumes(name):
    return {name: {"external": True, "name": name}} if name else {}


def is_model_mount(mount, role, target):
    if type(mount) is not dict:
        return False
    name = mount.get("source")
    return (
        type(name) is str
        and MODEL_VOLUME_NAME.fullmatch(name) is not None
        and mount == compose_mount(name, role, target)
        and mount["read_only"] is True
        and mount["volume"]["nocopy"] is True
    )


def has_model_mount(service, name, role, target):
    mounts = service.get("volumes") if type(service) is dict else None
    return (
        type(mounts) is list
        and len(mounts) == 1
        and is_model_mount(mounts[0], role, target)
        and mounts[0]["source"] == name
    )


def matches_mount(row, host, expected):
    """Compare both Docker's actual mount and its persisted subpath request."""
    name, target = expected["source"], expected["target"]
    volumes = [
        item
        for item in host.get("Mounts") or []
        if type(item) is dict and item.get("Type") == "volume"
    ]
    return (
        row.get("Type") == "volume"
        and row.get("Name") == name
        and row.get("Destination") == target
        and row.get("Driver") == "local"
        and row.get("RW") is False
        and row.get("Propagation") == ""
        and type(row.get("Source")) is str
        and Path(row["Source"]).is_absolute()
        and row["Source"].endswith(f"/volumes/{name}/_data")
        and len(volumes) == 1
        and matches_declared_mount(volumes[0], expected)
    )


def matches_declared_mount(actual, expected):
    return (
        actual.get("Type") == "volume"
        and actual.get("Source") == expected["source"]
        and actual.get("Target") == expected["target"]
        and actual.get("ReadOnly") is True
        and actual.get("VolumeOptions")
        == {"NoCopy": True, "Subpath": expected["volume"]["subpath"]}
        and actual["VolumeOptions"]["NoCopy"] is True
        and actual.get("Consistency", "") in {"", "default"}
        and actual.keys()
        <= {
            "Type",
            "Source",
            "Target",
            "ReadOnly",
            "VolumeOptions",
            "Consistency",
        }
    )
