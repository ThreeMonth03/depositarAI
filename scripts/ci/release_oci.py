"""Bind CI image scan inputs to the exported manifests and source revision."""

import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from scripts.ci import registry

OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
DOCKER_MANIFEST = "application/vnd.docker.distribution.manifest.v2+json"
AMD64 = {"os": "linux", "architecture": "amd64"}


def sha256(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def valid_digest(digest):
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError("Invalid image descriptor digest")
    return digest


def checked_json(raw, digest):
    if sha256(raw) != valid_digest(digest):
        raise ValueError("Image descriptor digest mismatch")
    return json.loads(raw)


def blob(layout, descriptor):
    digest = valid_digest(descriptor["digest"])
    raw = (layout / "blobs/sha256" / digest[7:]).read_bytes()
    if len(raw) != descriptor["size"]:
        raise ValueError("Image descriptor size mismatch")
    return checked_json(raw, digest)


def require_amd64(config):
    if any(config.get(key) != value for key, value in AMD64.items()):
        raise ValueError("Expected a linux/amd64 image")


def exported_image(layout):
    """Read the manifest and config digests from a single-platform export."""
    index = json.loads((layout / "index.json").read_bytes())
    (descriptor,) = index["manifests"]
    if descriptor["mediaType"] != OCI_MANIFEST:
        raise ValueError(
            "Expected one OCI image manifest without attestations"
        )
    manifest = blob(layout, descriptor)
    config = manifest["config"]
    require_amd64(blob(layout, config))
    return descriptor["digest"], config["digest"]


def registry_manifest(pin):
    """Resolve and verify the amd64 manifest of an immutable registry pin."""
    reference, digest = pin.rsplit("@", 1)
    with registry.image_inspections() as inspect:
        manifest = checked_json(inspect(pin, "--raw"), digest)
        if "manifests" in manifest:
            (descriptor,) = (
                entry
                for entry in manifest["manifests"]
                if entry.get("platform") == AMD64
                and entry["mediaType"] in {OCI_MANIFEST, DOCKER_MANIFEST}
            )
            digest = valid_digest(descriptor["digest"])
        reference = f"{reference}@{digest}"
        config = inspect(reference, "--format", "{{json .Image}}")
    require_amd64(json.loads(config))
    return reference


def source_binding():
    revision, tree = subprocess.check_output(
        ["git", "rev-parse", "HEAD", "HEAD^{tree}"], text=True, timeout=10
    ).splitlines()
    if revision != os.environ["GITHUB_SHA"]:
        raise ValueError("Image scan checkout does not match GITHUB_SHA")
    if subprocess.check_output(
        ["git", "status", "--porcelain", "--untracked-files=no"], timeout=10
    ):
        raise ValueError("Image scan requires a clean tracked tree")
    bake = registry.BAKE.read_bytes()
    committed = subprocess.check_output(
        ["git", "show", f"{tree}:{registry.BAKE.as_posix()}"], timeout=10
    )
    if bake != committed:
        raise ValueError(
            "Image scan Bake definition differs from the source commit"
        )
    workflow, _, _ = os.environ["GITHUB_WORKFLOW_REF"].partition("@")
    return {
        "source_sha": revision,
        "source_tree_sha": tree,
        "bake_sha256": sha256(bake),
        "event": os.environ["GITHUB_EVENT_NAME"],
        "ref": os.environ["GITHUB_REF"],
        "workflow_path": workflow.split("/", 2)[2],
        "run_id": os.environ["GITHUB_RUN_ID"],
        "run_attempt": os.environ["GITHUB_RUN_ATTEMPT"],
    }


def artifact(name):
    return f"release-oci-{os.environ['GITHUB_RUN_ATTEMPT']}-{name}"


def scan_input(root, name, pin):
    """Record the immutable input and print the path or pin for Trivy."""
    binding = source_binding()
    if pin:
        reference = registry_manifest(pin)
        image = {"pin": pin, "amd64_manifest": reference.rsplit("@", 1)[1]}
    else:
        if json.loads((root / "source-binding").read_bytes()) != binding:
            raise ValueError("Image scan source differs from the Bake source")
        layout = root / "oci"
        manifest, _ = exported_image(layout)
        reference = f"{layout}@{manifest}"
        image = {"amd64_manifest": manifest, "oci_artifact": artifact(name)}
    root.mkdir(parents=True, exist_ok=True)
    scan_time = datetime.now(UTC).isoformat(timespec="seconds")
    (root / f"{name}.json").write_text(
        json.dumps(binding | image | {"scan_time": scan_time}) + "\n"
    )
    return reference


def receipt(parts):
    """Require exactly one matching input record for each full-scan role."""
    from scripts.ci import container_inventory

    binding = source_binding()
    images = {}
    expected = {row["name"]: row for row in container_inventory.inventory()}
    if {path.stem for path in parts.glob("*.json")} != expected.keys():
        raise ValueError(
            "Release scan records do not match the image inventory"
        )
    for name, row in expected.items():
        record = json.loads((parts / f"{name}.json").read_bytes())
        if any(record.get(key) != value for key, value in binding.items()):
            raise ValueError(f"{name}: release scan record has another source")
        valid_digest(record["amd64_manifest"])
        reference = (
            {"pin": row["pin"]}
            if "pin" in row
            else {"oci_artifact": artifact(name)}
        )
        image = {key: record[key] for key in record.keys() - binding.keys()}
        if image != reference | {
            "amd64_manifest": record["amd64_manifest"],
            "scan_time": record["scan_time"],
        }:
            raise ValueError(f"{name}: release scan record has another image")
        images[name] = image
    return {
        "schema_version": 1,
        **binding,
        "scan_time": max(image["scan_time"] for image in images.values()),
        "images": images,
    }


def main(arguments):
    mode, directory, *options = arguments
    root = Path(directory)
    if mode == "config":
        print(exported_image(root)[1])
    elif mode == "bind":
        print(json.dumps(source_binding()))
    elif mode == "scan":
        print(scan_input(root, *options))
    elif mode == "receipt":
        print(json.dumps(receipt(root), indent=2, sort_keys=True))
    else:
        raise ValueError(f"Unknown image receipt operation: {mode}")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (
        ValueError,
        OSError,
        KeyError,
        subprocess.SubprocessError,
    ) as error:
        sys.exit(f"Release image scan: {error}")
