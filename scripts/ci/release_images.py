"""Publish one scanned image for each recipe to GitHub's registry."""

import hashlib
import json
import os
import subprocess
import sys
from base64 import b64encode
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from scripts.ci import container_inventory, registry
from search.operations import recipe_hash

HOST = "ghcr.io"
# Without the index types, the registry says that an index is unknown.
MANIFEST_TYPES = ", ".join(
    f"application/vnd.{name}+json"
    for name in (
        "oci.image.manifest.v1",
        "oci.image.index.v1",
        "docker.distribution.manifest.v2",
        "docker.distribution.manifest.list.v2",
    )
)
# Buildx can't show these answers. It reports a missing tag and a manifest
# that it refuses to read with the same words, "TAG: not found".
UNKNOWN = {
    ("MANIFEST_UNKNOWN", "manifest unknown"),
    ("NAME_UNKNOWN", "name unknown"),
    ("NAME_UNKNOWN", "repository name not known to registry"),
}
COMMAND_TIMEOUT = 60
# The reranker takes several minutes to compress and upload.
PUSH_TIMEOUT = 1200


class RegistryError(Exception):
    """An answer other than success, with the registry's own explanation."""

    def __init__(self, status, body):
        super().__init__(f"{HOST} answered {status}: {body}")
        self.status = status
        self.body = body


def fetch(path, **headers):
    request = Request(f"https://{HOST}/{path}")
    for name, value in headers.items():
        # Blob downloads redirect to a host that must not get the token.
        request.add_unredirected_header(name, value)
    try:
        with urlopen(request, timeout=COMMAND_TIMEOUT) as response:
            return response.read()
    except HTTPError as error:
        body = error.read(1000).decode(errors="replace")
        raise RegistryError(error.code, body) from error


def package(name):
    owner = os.environ["GITHUB_REPOSITORY_OWNER"].lower()
    return f"{owner}/depositarai-{name}"


def says_unknown(error):
    """Accept only the registry's own statement that a tag is unknown."""
    try:
        errors = json.loads(error.body)["errors"]
        answers = {(row["code"], row["message"]) for row in errors}
    except (KeyError, TypeError, ValueError):
        return False
    return error.status == 404 and bool(answers) and answers <= UNKNOWN


def published(name, recipe):
    """Return the digest under a recipe's tag, or None for an unknown tag."""
    print(f"Looking up {package(name)}:{recipe}", flush=True)
    user = f"{os.environ['GITHUB_ACTOR']}:{os.environ['GITHUB_TOKEN']}"
    scope = f"repository:{package(name)}:pull"
    query = urlencode({"service": HOST, "scope": scope})
    basic = "Basic " + b64encode(user.encode()).decode()
    grant = json.loads(fetch(f"token?{query}", Authorization=basic))
    bearer = "Bearer " + grant["token"]
    base = f"v2/{package(name)}"
    try:
        manifest = fetch(
            f"{base}/manifests/{recipe}",
            Authorization=bearer,
            Accept=MANIFEST_TYPES,
        )
    except RegistryError as error:
        if says_unknown(error):
            return None
        raise
    config = json.loads(manifest)["config"]["digest"]
    image = json.loads(fetch(f"{base}/blobs/{config}", Authorization=bearer))
    labels = image["config"].get("Labels") or {}
    if labels.get(recipe_hash.LABEL) != recipe:
        raise ValueError(f"the image tagged {recipe} has another recipe")
    return "sha256:" + hashlib.sha256(manifest).hexdigest()


def select(images):
    """Replace our selected images with those that the registry lacks."""
    others = [image for image in images if "recipe" not in image]
    releases = [
        image
        for image in container_inventory.inventory()
        if "recipe" in image
        and published(image["name"], image["recipe"]) is None
    ]
    return others, releases


def docker(*arguments, **options):
    return subprocess.run(
        ["docker", *arguments],
        check=True,
        stdout=subprocess.PIPE,
        text=True,
        timeout=COMMAND_TIMEOUT,
        **options,
    ).stdout.strip()


def push(tag):
    """Sign in for this push only, so that no other step can use the token."""
    with TemporaryDirectory() as directory:
        environment = {**os.environ, "DOCKER_CONFIG": directory}
        user = ("--username", os.environ["GITHUB_ACTOR"], "--password-stdin")
        token = os.environ["GITHUB_TOKEN"]
        docker("login", *user, HOST, input=token, env=environment)
        return registry.push_image(
            tag, timeout=PUSH_TIMEOUT, environment=environment
        )


def publish(name, recipe):
    """Push the scanned image unless the recipe already has one."""
    temporary = Path(os.environ["RUNNER_TEMP"])
    image = (temporary / "image.id").read_text().strip()
    report = json.loads((temporary / "scan" / f"{name}.json").read_bytes())
    if report["ArtifactName"] != image:
        raise ValueError("the scan report is for another image")
    if digest := published(name, recipe):
        print(f"Another run already published {digest}")
        return 0
    repository = f"{HOST}/{package(name)}"
    docker("tag", image, f"{repository}:{recipe}")
    if status := push(f"{repository}:{recipe}"):
        return status
    # Docker records the digests under which it pushed this exact image.
    digests = docker("image", "inspect", "--format", "{{.RepoDigests}}", image)
    pushed = f"{repository}@{published(name, recipe)}"
    if pushed not in digests.strip("[]").split():
        raise ValueError(f"the tag {recipe} is not the scanned image")
    print(f"Published {pushed}")
    return 0


def main(action):
    if action == "publish":
        return publish(os.environ["IMAGE_NAME"], os.environ["IMAGE_RECIPE"])
    images, releases = select(json.loads(os.environ["SELECTED_IMAGES"]))
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        print("images=" + json.dumps(images), file=output)
        print("releases=" + json.dumps(releases), file=output)
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
