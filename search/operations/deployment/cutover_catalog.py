"""Verify the target catalog without changing its current release leases."""

from search.operations.catalog import client_lease, execution, query
from search.operations.deployment import runtime_docker, source_bundle
from search.operations.deployment.images import build as image_build
from search.operations.deployment.release import peer


def lock_for_plan(config, plan):
    """Locate the lock for the selected slot before running catalog probes."""
    project = plan.get("project")
    match = peer.CATALOG_PROJECT.fullmatch(
        project if type(project) is str else ""
    )
    if match is None:
        raise ValueError("catalog_plan_invalid")
    data = config.state_root / "catalogs" / match[1] / "data"
    if plan.get("data_root") != str(data):
        raise ValueError("catalog_plan_invalid")
    return execution.operation_lock({"data": data}, recheck=True)


def _client(docker, item, catalog, network):
    lease = item["lease.json"]
    role = client_lease.SERVICE
    complete = item["complete.json"]
    image = peer._inspect(
        docker,
        complete["image_ids"][role],
        complete["image_config_sha256"][role],
    )
    if any(
        image["Config"]["Labels"].get(name) != value
        for name, value in client_lease._source_labels(lease).items()
    ):
        raise ValueError("update_catalog_client_image_changed")
    environment = image["Config"]["Env"]
    proof = {
        "schema_version": 1,
        "revision": lease["revision"],
        "service": role,
        "source_sha256": lease["source_sha256"],
        "image_id": image["Id"],
        "image_environment_sha256": execution.digest_record(
            source_bundle.parse_image_environment(environment)
        ),
    }
    (row,) = image_build._json(
        docker.call(["inspect", lease["api_container_id"]])
    )
    return {
        "lease": lease,
        "catalog_identity": catalog,
        "release_compose": item["compose.json"],
        "image_proof": proof,
        "image_environment": environment,
        "api_container": row,
        "catalog_network": network,
    }


def _leased(context, docker, releases, authority, images):
    plan = context["plan"]
    ids, names = runtime_inventory(docker, context)
    (network_name,) = names
    (network,) = image_build._json(
        docker.call(["network", "inspect", network_name])
    )
    rows = image_build._json(docker.call(["inspect", *sorted(ids)]))
    execution.validate_storage_mounts(
        execution.require_storage(context), rows, context=context
    )
    clients = [
        _client(docker, item, authority["catalog_identity"], network)
        for item in releases
    ]
    member = clients[0]
    result = client_lease.validate_leased_runtime(
        plan,
        context["compose"],
        images,
        rows,
        lease=member["lease"],
        catalog_network=network,
        catalog_identity=member["catalog_identity"],
        release_compose=member["release_compose"],
        image_proof=member["image_proof"],
        image_environment=member["image_environment"],
        api_container=member["api_container"],
        core_image_inspections={
            role: docker.inspect(proof["image_id"])
            for role, proof in images.items()
        },
        shared_clients=clients,
    )
    proof = {
        "container_ids": result["catalog_container_ids"],
        "network_id": result["catalog_network_id"],
    }
    return proof, rows, network


def runtime_inventory(docker, context):
    project = context["plan"]["project"]
    ids, names = runtime_docker.project_inventory(docker, project)
    if len(ids) != len(context["compose"]["services"]) or names != {
        project + "_search_backend"
    }:
        raise ValueError("update_catalog_inventory_changed")
    return ids, names


def verify(context, docker, releases, authority, images, *, deadline):
    clients = [
        item
        for item in releases
        if item["lease.json"]["catalog_project"] == context["plan"]["project"]
    ]

    def observe(current):
        if clients:
            return _leased(current, docker, clients, authority, images)
        runtime_inventory(docker, current)
        return execution.inspect_runtime(
            current, images, include_snapshot=True
        )

    if (
        query.verify_preflight(
            context, observe_runtime=observe, deadline=deadline
        )
        != authority
    ):
        raise ValueError("update_catalog_authority_changed")
    return authority["runtime"]["container_ids"]["ollama-embedding"]
