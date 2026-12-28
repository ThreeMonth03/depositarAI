"""Read what the monitoring chart gives its programs from a rendered chart."""

import json
from pathlib import PurePosixPath

import yaml

Files = dict[PurePosixPath, str]
ALERTS = PurePosixPath("/etc/grafana/provisioning/alerting")
# The cluster itself supplies this one.
CLUSTER_CA = "kube-root-ca.crt"


def workload(items: list[dict], role: str) -> tuple[dict, dict]:
    """Return the Pod of a program and the container that runs it."""
    (pod,) = (
        item["spec"]["template"]["spec"]
        for item in items
        if item["kind"] in ("StatefulSet", "Deployment")
        and item["metadata"]["name"].endswith(f"-obs-{role}")
    )
    (container,) = (row for row in pod["containers"] if row["name"] == role)
    return pod, container


def _config_maps(volume: dict) -> list[str]:
    sources = volume.get("projected", {}).get("sources", [volume])
    maps = [item["configMap"] for item in sources if "configMap" in item]
    for source in maps:
        if "items" in source and source["name"] != CLUSTER_CA:
            raise ValueError("unsupported ConfigMap path remapping")
    return [source["name"] for source in maps]


def mounted_files(items: list[dict], pod: dict, container: dict) -> Files:
    """Return the text of each file that a container gets from the chart."""
    maps = {
        item["metadata"]["name"]: item["data"]
        for item in items
        if item["kind"] == "ConfigMap"
    }
    maps[CLUSTER_CA] = {}
    volumes = {item["name"]: _config_maps(item) for item in pod["volumes"]}
    files = {}
    for mount in container["volumeMounts"]:
        target = PurePosixPath(mount["mountPath"])
        for name in volumes.get(mount["name"], ()):
            if key := mount.get("subPath"):
                files[target] = maps[name][key]
            else:
                files |= {target / key: maps[name][key] for key in maps[name]}
    return files


def provisioned(files: Files) -> dict[str, list[dict]]:
    """Return what Grafana must list after a start with these files."""
    alerts = [
        yaml.safe_load(text)
        for path, text in files.items()
        if path.parent == ALERTS
    ]
    return {
        "rules": [
            rule
            for file in alerts
            for group in file.get("groups", [])
            for rule in group["rules"]
        ],
        "contacts": [
            {**receiver, "name": point["name"]}
            for file in alerts
            for point in file.get("contactPoints", [])
            for receiver in point["receivers"]
        ],
        "policies": [
            policy for file in alerts for policy in file.get("policies", [])
        ],
        "dashboards": [
            json.loads(text)
            for path, text in files.items()
            if path.suffix == ".json"
        ],
    }
