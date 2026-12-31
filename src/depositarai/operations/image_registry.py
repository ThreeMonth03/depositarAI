"""Find the images that main published in GitHub's container registry.

A tag and a label don't tell who built an image. So we accept an image only
if the workflow on main has signed its digest.

As a command, print the chart values that release the checked-out commit, or
the digest of one image: image_registry.py NAME RECIPE
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from base64 import b64encode
from collections.abc import Mapping
from functools import cache
from http.client import HTTPException, IncompleteRead
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from depositarai.operations import recipe_hash
from depositarai.transport.http import connection_advice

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
# Manifests, configurations and signatures are much smaller.
MAX_BYTES = 8 << 20
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
# What reading a JSON document of another author can raise.
UNREADABLE = (KeyError, TypeError, ValueError, RecursionError)
# A release trusts this repository, whatever its environment says.
REPOSITORY = "ThreeMonth03/depositarAI"
MAIN = "refs/heads/main"
BUNDLE = "application/vnd.dev.sigstore.bundle.v0.3+json"


class RegistryError(Exception):
    """An answer other than success, with the registry's own explanation."""

    def __init__(self, status: int, body: str):
        super().__init__(f"{HOST} answered {status}: {body}")
        self.status = status
        self.body = body


class MissingImagesError(ValueError):
    """The workflow on main hasn't published these images."""


# What a lookup can raise
FAILURES = (OSError, RegistryError, subprocess.SubprocessError, *UNREADABLE)


def explain(error: Exception):
    """Say in fixed words why a lookup failed. An error can quote a reply."""
    if isinstance(error, MissingImagesError):
        return str(error)
    if isinstance(error, RegistryError):
        return f"{HOST} refused the request with HTTP {error.status}."
    if isinstance(error, (URLError, TimeoutError, ConnectionError)):
        return connection_advice(error, HOST, "this machine")
    if isinstance(error, (FileNotFoundError, subprocess.SubprocessError)):
        return "gh can't check signatures. Try gh attestation trusted-root."
    return f"the lookup at {HOST} failed. Try again later."


def fetch(path: str, **headers: str):
    request = Request(f"https://{HOST}/{path}")
    for name, value in headers.items():
        # Blob downloads redirect to a host that must not get the token.
        request.add_unredirected_header(name, value)
    try:
        return read_answer(request)
    except HTTPException as error:
        # Callers handle a broken answer like a lost connection.
        message = f"{HOST} sent a broken answer: {error}"
        raise ConnectionError(message) from error


def read_answer(request: Request):
    try:
        with urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            content = response.read(MAX_BYTES + 1)
    except HTTPError as error:
        body = error.read(1000).decode(errors="replace")
        raise RegistryError(error.code, body) from error
    if len(content) > MAX_BYTES:
        raise ValueError(f"{HOST} sent more than {MAX_BYTES} bytes")
    if response.length:
        # Python returns the short text and raises nothing in this case.
        raise IncompleteRead(content, response.length)
    return content


def package(name: str):
    return f"{REPOSITORY.lower()}-{name}"


def says_unknown(error: RegistryError):
    """Accept only the registry's own statement that a tag is unknown."""
    try:
        errors = json.loads(error.body)["errors"]
        answers = {(row["code"], row["message"]) for row in errors}
    except (KeyError, TypeError, ValueError):
        return False
    return error.status == 404 and bool(answers) and answers <= UNKNOWN


class Package:
    """Read one of our packages with one token."""

    def __init__(self, name: str, login: str | None = None):
        headers = {}
        if login:
            basic = b64encode(login.encode()).decode()
            headers["Authorization"] = f"Basic {basic}"
        self.path = f"v2/{package(name)}"
        scope = f"repository:{package(name)}:pull"
        query = urlencode({"service": HOST, "scope": scope})
        self.token = json.loads(fetch(f"token?{query}", **headers))["token"]

    def get(self, kind: str, reference: str):
        return fetch(
            f"{self.path}/{kind}/{reference}",
            Authorization=f"Bearer {self.token}",
            Accept=MANIFEST_TYPES,
        )

    def manifest(self, tag: str):
        """Return the manifest under a tag, or None for an unknown tag."""
        try:
            return self.get("manifests", tag)
        except RegistryError as error:
            if says_unknown(error):
                return None
            raise

    def content(self, kind: str, digest: str):
        """Read what another document names, and check that it is the same."""
        if not DIGEST.fullmatch(digest):
            raise ValueError("not a digest")
        content = self.get(kind, digest)
        if digest_of(content) != digest:
            raise ValueError(f"{HOST} sent other content for {digest}")
        return content

    def attestation(self, row: Mapping[str, Any]):
        """Read one entry of the list, or return None if we can't."""
        try:
            if row["artifactType"] != BUNDLE:
                return None
            statement = json.loads(self.content("manifests", row["digest"]))
            [layer] = statement["layers"]
            return json.loads(self.content("blobs", layer["digest"]))
        except UNREADABLE:
            return None
        except RegistryError as error:
            if error.status == 404:
                return None
            raise

    def attestations(self, manifest: bytes):
        """Return the statements about an image that may have a signature.

        An entry that we can't read is no signature, and it hides no other.
        """
        try:
            # GitHub's registry has no referrers API, only its fallback tag.
            index = self.manifest(digest_of(manifest).replace(":", "-"))
            rows = [*json.loads(index)["manifests"]] if index else []
        except UNREADABLE:
            rows = []
        return filter(None, map(self.attestation, rows))


def digest_of(manifest: bytes):
    return "sha256:" + hashlib.sha256(manifest).hexdigest()


@cache
def trusted_root():
    """Fetch the keys behind the signatures once, and fail without them.

    So an unreachable key server never looks like a missing signature.
    """
    command = ("gh", "attestation", "trusted-root")
    result = subprocess.run(
        command, check=True, stdout=subprocess.PIPE, timeout=REQUEST_TIMEOUT
    )
    return result.stdout


def built_by_main(name: str, manifest: bytes, attestation: Mapping[str, Any]):
    """Check offline that main's workflow signed exactly these bytes."""
    workflow = "ci-image.yml" if name == "ci" else "container-images.yml"
    path = f"{REPOSITORY}/.github/workflows/{workflow}@{MAIN}"
    policy = (
        f"--repo={REPOSITORY}",
        f"--cert-identity=https://github.com/{path}",
        f"--source-ref={MAIN}",
        "--deny-self-hosted-runners",
    )
    with TemporaryDirectory() as directory:
        image, bundle, root = (
            Path(directory) / file
            for file in ("manifest", "bundle.jsonl", "root.jsonl")
        )
        image.write_bytes(manifest)
        bundle.write_text(json.dumps(attestation))
        root.write_bytes(trusted_root())
        command = ("gh", "attestation", "verify", image, "--bundle", bundle)
        result = subprocess.run(
            (*command, "--custom-trusted-root", root, *policy),
            check=False,
            stdout=subprocess.DEVNULL,
            timeout=REQUEST_TIMEOUT,
        )
    return result.returncode == 0


def published(name: str, recipe: str, *, login: str | None = None):
    """Return the digest that main published for a recipe, or None."""
    print(f"Looking up {package(name)}:{recipe}", file=sys.stderr, flush=True)
    registry = Package(name, login)
    if (manifest := registry.manifest(recipe)) is None:
        return None
    digest = digest_of(manifest)
    if not any(
        built_by_main(name, manifest, attestation)
        for attestation in registry.attestations(manifest)
    ):
        print(f"The workflow on main didn't sign {digest}", file=sys.stderr)
        return None
    config = json.loads(manifest)["config"]["digest"]
    image = json.loads(registry.content("blobs", config))
    labels = image["config"].get("Labels") or {}
    if labels.get(recipe_hash.LABEL) != recipe:
        print(f"{digest} is the image of another recipe", file=sys.stderr)
        return None
    return digest


def reference(name: str, recipe: str, digest: str):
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
        raise MissingImagesError(
            f"main has not published {', '.join(missing)} for this commit. "
            "A new commit needs about an hour, so try again then. If it is "
            "older, check the container image workflow on main."
        )
    return images


def main(*image: str):
    if image:
        print(published(*image) or "")
    else:
        print(json.dumps({"images": release_images()}, indent=2))


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except FAILURES as error:
        sys.exit(f"Can't find the published images: {explain(error)}")
