"""Find our published images in GitHub's container registry.

As a command, print the chart values that release the checked-out commit.
"""

import hashlib
import json
import sys
from base64 import b64encode
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from depositarai.operations import recipe_hash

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
REQUEST_TIMEOUT = 60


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
        with urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            return response.read()
    except HTTPError as error:
        body = error.read(1000).decode(errors="replace")
        raise RegistryError(error.code, body) from error


def package(name):
    # A release trusts this account, whatever its environment says.
    return f"threemonth03/depositarai-{name}"


def says_unknown(error):
    """Accept only the registry's own statement that a tag is unknown."""
    try:
        errors = json.loads(error.body)["errors"]
        answers = {(row["code"], row["message"]) for row in errors}
    except (KeyError, TypeError, ValueError):
        return False
    return error.status == 404 and bool(answers) and answers <= UNKNOWN


def published(name, recipe, *, login=None):
    """Return the digest under a recipe's tag, or None for an unknown tag."""
    print(f"Looking up {package(name)}:{recipe}", file=sys.stderr, flush=True)
    headers = {}
    if login:
        basic = b64encode(login.encode()).decode()
        headers["Authorization"] = f"Basic {basic}"
    scope = f"repository:{package(name)}:pull"
    query = urlencode({"service": HOST, "scope": scope})
    token = json.loads(fetch(f"token?{query}", **headers))["token"]
    bearer = f"Bearer {token}"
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


def reference(name, recipe, digest):
    return f"{HOST}/{package(name)}:{recipe}@{digest}"


def release_images():
    """Name the published image of every recipe in this checkout."""
    images, missing = {}, []
    for name, recipe in recipe_hash.published_recipes().items():
        if digest := published(name, recipe):
            images[name] = reference(name, recipe, digest)
        else:
            missing.append(name)
    if missing:
        raise ValueError(
            f"main has not published {', '.join(missing)} for this commit. "
            "Check the container image workflow on main."
        )
    return images


if __name__ == "__main__":
    try:
        print(json.dumps({"images": release_images()}, indent=2))
    except (OSError, RegistryError, ValueError) as error:
        sys.exit(f"Can't find the images of this release: {error}")
