"""Image identity rules shared by payload export and restore admission."""

import hashlib

from search.operations.deployment import source_bundle
from search.operations.deployment.images import build as image_build
from search.operations.deployment.payload import contract
from search.operations.shared import private_io


def registry_digest(reference):
    """Drop the tag while retaining the repository and its pinned digest."""
    tagged, digest = reference.split("@", 1)
    repository, _, name = tagged.rpartition("/")
    return f"{repository}/{name.split(':', 1)[0]}@{digest}"


def check_image(role, entry, inspected, plan):
    """Compare a daemon inspection to the package's authenticated identity."""
    if (
        type(inspected) is not dict
        or inspected.get("Id") != entry["image_id"]
        or inspected.get("Os") != "linux"
        or inspected.get("Architecture") != "amd64"
    ):
        contract.fail("image_identity_mismatch")
    environment, labels = contract.image_environment(inspected.get("Config"))
    if (
        hashlib.sha256(private_io.canonical(environment)).hexdigest()
        != entry["image_environment_sha256"]
    ):
        contract.fail("image_environment_changed")
    if "reference" in entry:
        digest = registry_digest(entry["reference"])
        repo_digests = inspected.get("RepoDigests")
        if (
            type(repo_digests) is not list
            or any(type(value) is not str for value in repo_digests)
            or digest not in repo_digests
        ):
            contract.fail("registry_digest_mismatch")
        return
    if labels.get("org.opencontainers.image.revision") != entry["revision"]:
        contract.fail("image_source_mismatch")
    if role in image_build.SERVICES:
        if (
            labels.get(source_bundle.LABEL_PREFIX + "sha256")
            != entry["source_sha256"]
        ):
            contract.fail("image_source_digest_mismatch")
    elif role != "opensearch-hash":
        prefix = "io.depositar.ai.catalog."
        if (
            labels.get(prefix + "project") != plan["catalog"]["project"]
            or labels.get(prefix + "source-sha256") != entry["source_sha256"]
        ):
            contract.fail("catalog_image_mismatch")
