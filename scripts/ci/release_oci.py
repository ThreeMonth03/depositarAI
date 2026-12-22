"""Bind CI image scan inputs to the exported manifests and source revision."""

import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from tempfile import mkdtemp

from scripts.ci import registry

OCI_INDEX = "application/vnd.oci.image.index.v1+json"
OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
OCI_CONFIG = "application/vnd.oci.image.config.v1+json"
DOCKER_MANIFEST = "application/vnd.docker.distribution.manifest.v2+json"
REFERENCE_TYPE = "vnd.docker.reference.type"
ATTESTATION = "attestation-manifest"
AMD64 = {"os": "linux", "architecture": "amd64"}


@dataclass(frozen=True)
class _ExportedImage:
    descriptor: dict
    manifest: dict
    config_digest: str
    wrapped: bool


def sha256(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def valid_digest(digest):
    if not isinstance(digest, str) or not re.fullmatch(
        r"sha256:[0-9a-f]{64}", digest
    ):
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
    value = checked_json(raw, digest)
    if not isinstance(value, dict):
        raise TypeError(f"Expected an OCI object at {digest}")
    return value


def require_amd64(config):
    if not isinstance(config, dict):
        raise TypeError("Expected linux/amd64 platform metadata")
    if any(config.get(key) != value for key, value in AMD64.items()):
        platform = f"{config.get('os')}/{config.get('architecture')}"
        raise ValueError(f"Expected a linux/amd64 image, found {platform}")


def index_descriptor(index, name):
    if not isinstance(index, dict):
        raise TypeError(f"Expected an OCI index object in {name}")
    entries = index.get("manifests")
    media_type = index.get("mediaType")
    if not isinstance(entries, list) or any(
        not isinstance(entry, dict) for entry in entries
    ):
        raise ValueError(f"{name} mediaType={media_type!r} invalid manifests")
    types = [entry.get("mediaType") for entry in entries]
    annotations = [entry.get("annotations", {}) for entry in [index, *entries]]
    if any(not isinstance(entry, dict) for entry in annotations):
        raise ValueError(f"{name} has invalid descriptor annotations")
    references = [
        entry[REFERENCE_TYPE]
        for entry in annotations
        if REFERENCE_TYPE in entry
    ]
    details = (
        f"{name} mediaType={media_type!r}, descriptor count={len(entries)}, "
        f"descriptor mediaTypes={types!r}, {REFERENCE_TYPE}={references!r}"
    )
    if ATTESTATION in references:
        raise ValueError(f"{details}. Attestation manifests are forbidden")
    if (
        index.get("schemaVersion") != 2
        or index.get("mediaType", OCI_INDEX) != OCI_INDEX
        or len(entries) != 1
    ):
        raise ValueError(f"{details}. Expected one descriptor in an OCI index")
    return entries[0], details


def inspect_export(layout):
    """Admit the single image descriptor used for scanning and promotion."""
    index = json.loads((layout / "index.json").read_bytes())
    descriptor, details = index_descriptor(index, "index.json")
    wrapped = descriptor.get("mediaType") == OCI_INDEX
    try:
        if wrapped:
            require_amd64(descriptor.get("platform", AMD64))
            descriptor, nested = index_descriptor(
                blob(layout, descriptor), "child index"
            )
            details = f"{details}. {nested}"
        if descriptor.get("mediaType") != OCI_MANIFEST:
            raise ValueError("Expected one OCI image manifest")
        require_amd64(descriptor.get("platform", AMD64))
        manifest = blob(layout, descriptor)
        config = manifest["config"]
        if (
            manifest.get("mediaType", OCI_MANIFEST) != OCI_MANIFEST
            or not isinstance(config, dict)
            or config.get("mediaType") != OCI_CONFIG
        ):
            raise ValueError(
                "Expected OCI image manifest and config mediaTypes"
            )
        annotations = manifest.get("annotations", {})
        if (
            not isinstance(annotations, dict)
            or annotations.get(REFERENCE_TYPE) == ATTESTATION
            or "artifactType" in manifest
            or "subject" in manifest
        ):
            raise ValueError("Expected a runnable image without attestations")
        require_amd64(blob(layout, config))
    except (KeyError, OSError, TypeError, ValueError) as error:
        raise ValueError(f"{details}. {error}") from error
    return _ExportedImage(descriptor, manifest, config["digest"], wrapped)


def exported_image(layout):
    """Read the manifest and config digests from a single-platform export."""
    image = inspect_export(layout)
    return image.descriptor["digest"], image.config_digest


def scan_layout(layout, image):
    if not image.wrapped:
        return layout
    # Trivy 0.77 resolves an explicit digest against the top-level descriptors.
    # Expose the verified child there while retaining the original OCI export.
    view = Path(mkdtemp(prefix="scan-oci-", dir=layout.parent))
    for name in ("blobs", "oci-layout"):
        (view / name).symlink_to((layout / name).resolve())
    (view / "index.json").write_text(
        json.dumps(
            {
                "schemaVersion": 2,
                "mediaType": OCI_INDEX,
                "manifests": [image.descriptor],
            }
        )
    )
    return view


def amd64_child(index):
    (descriptor,) = (
        entry
        for entry in index["manifests"]
        if entry.get("platform") == AMD64
        and entry["mediaType"] in {OCI_MANIFEST, DOCKER_MANIFEST}
    )
    return valid_digest(descriptor["digest"])


def registry_manifest(pin):
    """Resolve and verify the amd64 manifest of an immutable registry pin."""
    reference, digest = pin.rsplit("@", 1)
    with registry.image_inspections() as inspect:
        manifest = checked_json(inspect(pin, "--raw"), digest)
        if "manifests" in manifest:
            digest = amd64_child(manifest)
        reference = f"{reference}@{digest}"
        config = inspect(reference, "--format", "{{json .Image}}")
    require_amd64(json.loads(config))
    return reference


def checkout_binding(expected_revision=None):
    revision, tree = subprocess.check_output(
        ["git", "rev-parse", "HEAD", "HEAD^{tree}"], text=True, timeout=10
    ).splitlines()
    if expected_revision is not None and revision != expected_revision:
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
    return {
        "source_sha": revision,
        "source_tree_sha": tree,
        "bake_sha256": sha256(bake),
    }


def source_binding():
    checkout = checkout_binding(os.environ["GITHUB_SHA"])
    workflow, _, _ = os.environ["GITHUB_WORKFLOW_REF"].partition("@")
    return {
        **checkout,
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
        exported = inspect_export(layout)
        manifest = exported.descriptor["digest"]
        reference = f"{scan_layout(layout, exported)}@{manifest}"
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
        TypeError,
        OSError,
        KeyError,
        subprocess.SubprocessError,
    ) as error:
        sys.exit(f"Release image scan: {error}")
