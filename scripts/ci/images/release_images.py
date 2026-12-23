"""Publish one scanned image for each recipe to GitHub's registry."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from depositarai.operations import image_registry
from scripts.ci.images import container_inventory, registry

COMMAND_TIMEOUT = 60
# The reranker takes several minutes to compress and upload.
PUSH_TIMEOUT = 1200
LOOKUPS_AFTER_PUSH = 10
LOOKUP_PAUSE = 3


def published(name, recipe):
    login = f"{os.environ['GITHUB_ACTOR']}:{os.environ['GITHUB_TOKEN']}"
    return image_registry.published(name, recipe, login=login)


def select_missing(images):
    """Replace our selected images with those that the registry lacks."""
    others = [image for image in images if "recipe" not in image]
    releases = [
        image
        for image in container_inventory.inventory()
        if "recipe" in image
        and published(image["name"], image["recipe"]) is None
    ]
    return others, releases


def select_published(images):
    """Scan each image that k3s runs from the registry, not from a build."""
    for image in images:
        name, recipe = image["name"], image.get("recipe")
        if recipe and (digest := published(name, recipe)):
            source = {key: image[key] for key in ("path", "line", "platform")}
            pin = image_registry.reference(name, recipe, digest)
            yield {"name": name, "pin": pin, **source}
        else:
            yield image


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
        docker(
            "login", *user, image_registry.HOST, input=token, env=environment
        )
        return registry.push_image(
            tag, timeout=PUSH_TIMEOUT, environment=environment
        )


def published_after_push(name, recipe):
    """Look up a new tag, which the registry can call unknown at first."""
    for _ in range(LOOKUPS_AFTER_PUSH):
        if digest := published(name, recipe):
            return digest
        time.sleep(LOOKUP_PAUSE)
    raise ValueError(f"the registry doesn't show the pushed tag {recipe}")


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
    repository = f"{image_registry.HOST}/{image_registry.package(name)}"
    docker("tag", image, f"{repository}:{recipe}")
    if status := push(f"{repository}:{recipe}"):
        return status
    # Docker records the digests under which it pushed this exact image.
    digests = docker("image", "inspect", "--format", "{{.RepoDigests}}", image)
    pushed = f"{repository}@{published_after_push(name, recipe)}"
    if pushed not in digests.strip("[]").split():
        raise ValueError(f"the tag {recipe} is not the scanned image")
    print(f"Published {pushed}")
    return 0


def main(action):
    if action == "publish":
        return publish(os.environ["IMAGE_NAME"], os.environ["IMAGE_RECIPE"])
    images, releases = json.loads(os.environ["SELECTED_IMAGES"]), []
    if os.environ["GITHUB_EVENT_NAME"] == "push":
        images, releases = select_missing(images)
    else:
        images = list(select_published(images))
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        print("images=" + json.dumps(images), file=output)
        print("releases=" + json.dumps(releases), file=output)
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
