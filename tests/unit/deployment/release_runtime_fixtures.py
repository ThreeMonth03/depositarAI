"""Sealed CPU release evidence for the model-volume integration fixture."""

import copy

from search.operations.catalog import client_lease
from search.operations.deployment.release import runtime as release_runtime
from tests.unit.catalog.test_client_lease import evidence as client_evidence
from tests.unit.catalog.volume_fixtures import set_embedding_mount


def volume_release_evidence(digests, observed, *, catalog_slot):
    """Bind the observed embedding mount to the synthetic release."""
    values = client_evidence(model_digests=digests, catalog_slot=catalog_slot)
    compose = values.pop("release_compose")
    api = values.pop("api_container")
    web = compose["services"]["web"]
    web.update(
        image="sha256:" + "a" * 64,
        labels={
            "org.opencontainers.image.revision": values["lease"]["revision"],
            "io.depositar.ai.source.revision": values["lease"]["revision"],
            "io.depositar.ai.source.service": "web",
            "io.depositar.ai.source.sha256": "f" * 64,
        },
    )
    compose["services"]["filtered-embedding"]["image"] = "sha256:" + "b" * 64
    values["lease"]["release_compose_sha256"] = client_lease.lease_digest(
        compose
    )
    images = {
        "conversation-api": {
            "Id": values["lease"]["api_image_id"],
            "Config": {
                "Cmd": list(client_lease.API_COMMAND),
                "Entrypoint": None,
                "WorkingDir": "/app",
                "Env": list(values["image_environment"]),
                "Labels": copy.deepcopy(
                    compose["services"]["conversation-api"]["labels"]
                ),
            },
        },
        "web": {
            "Id": web["image"],
            "Config": {
                "Cmd": list(release_runtime.WEB_COMMAND),
                "Entrypoint": None,
                "WorkingDir": "/app",
                "Env": [
                    "PATH=/usr/bin",
                    "SOURCE_REVISION=" + values["lease"]["revision"],
                ],
                "Labels": copy.deepcopy(web["labels"]),
            },
        },
        "filtered-embedding": {
            "Id": compose["services"]["filtered-embedding"]["image"],
            "Config": {
                "Cmd": ["serve"],
                "Entrypoint": ["/bin/ollama"],
                "WorkingDir": "",
                "Env": ["PATH=/usr/bin", "NVIDIA_VISIBLE_DEVICES=all"],
            },
        },
    }
    api["Config"]["StdinOnce"] = False
    api["RestartCount"] = 0
    api["State"].update(
        Restarting=False,
        Dead=False,
        Pid=1001,
        StartedAt="2026-10-12T01:02:03.000000000Z",
    )
    containers = [api]
    website = compose["networks"]["website"]["name"]
    website_id = values["lease"]["network_ids"][website]
    cpu_services = (("web", "4" * 64), ("filtered-embedding", "5" * 64))
    for index, (role, container_id) in enumerate(cpu_services, 2):
        service, image = compose["services"][role], images[role]
        row = copy.deepcopy(api)
        row.update(Id=container_id, Image=image["Id"])
        row["State"]["Pid"] = 1000 + index
        row["Config"].update(
            Image=image["Id"],
            User=service["user"],
            Cmd=service.get("command", image["Config"]["Cmd"]),
            Entrypoint=image["Config"]["Entrypoint"],
            WorkingDir=image["Config"]["WorkingDir"],
            Env=[
                key + "=" + value
                for key, value in (
                    dict(
                        entry.split("=", 1) for entry in image["Config"]["Env"]
                    )
                    | service["environment"]
                ).items()
            ],
            Labels={
                **service.get("labels", {}),
                "com.docker.compose.project": compose["name"],
                "com.docker.compose.service": role,
                "com.docker.compose.oneoff": "False",
            },
            Healthcheck={
                "Test": list(service["healthcheck"]["test"]),
                "Retries": 5,
                "Interval": 20 * 10**9,
                "Timeout": 5 * 10**9,
                "StartPeriod": 0,
                "StartInterval": 0,
            },
        )
        row["HostConfig"].update(
            CpuShares=service.get("cpu_shares", 0),
            NanoCpus=service["cpus"] * 10**9,
            Memory=service["mem_limit"],
            MemorySwap=service["memswap_limit"],
            PidsLimit=service["pids_limit"],
            NetworkMode=website,
            Tmpfs={
                entry.split(":", 1)[0]: entry.split(":", 1)[1]
                for entry in service["tmpfs"]
            },
        )
        row["Mounts"] = [
            {
                "Type": mount["type"],
                "Source": mount["source"],
                "Destination": mount["target"],
                "RW": not mount["read_only"],
                "Propagation": "rprivate",
            }
            for mount in service["volumes"]
        ]
        row["NetworkSettings"] = {
            "Ports": {},
            "Networks": {
                website: {
                    "NetworkID": website_id,
                    "Aliases": [role, compose["name"] + "-web"],
                }
            },
        }
        if role == "web" and "sessions" in compose["networks"]:
            session_network = compose["networks"]["sessions"]["name"]
            row["NetworkSettings"]["Networks"][session_network] = {
                "NetworkID": values["lease"]["network_ids"][session_network],
                "Aliases": ["web"],
            }
        containers.append(row)
    network = {
        "Id": website_id,
        "Name": website,
        "Driver": "bridge",
        "Scope": "local",
        "Internal": True,
        "Attachable": False,
        "Ingress": False,
        "Labels": {
            "com.docker.compose.project": compose["name"],
            "com.docker.compose.network": "website",
        },
        "Containers": {
            row["Id"]: {"Name": "not-authority"} for row in containers
        },
    }
    set_embedding_mount(containers[2], observed)
    return {
        **values,
        "compose": compose,
        "images": images,
        "containers": containers,
        "networks": [network],
    }
