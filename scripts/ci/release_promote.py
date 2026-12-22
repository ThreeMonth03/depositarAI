"""Promote the exact images admitted by the release scan."""

import argparse
import hashlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

from scripts.ci import container_inventory, release_oci
from search.operations import image_recipes
from search.operations.catalog import execution
from search.operations.config import load_config
from search.serialization import strict_json

REPOSITORY = "ThreeMonth03/depositarAI"
WORKFLOW = ".github/workflows/container-images.yml"
GH_REPO = f"repos/{REPOSITORY}"
READ_ERRORS = (
    KeyError,
    OSError,
    TypeError,
    ValueError,
    subprocess.SubprocessError,
)
IMAGE_GUARD = "deploy/charts/observability/files/image-filesystem.py"
ROLES = {
    "answer-model": "scope-model",
    "ollama-embedding": "filtered-embedding",
    "quota-redis": "session-redis",
    "office-origin": "public-edge",
    "fixture-search": "web",
    "catalog-staging": "conversation-api",
}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def command(argv, *, timeout, capture=True):
    with subprocess.Popen(
        argv,
        stdout=subprocess.PIPE if capture else None,
        start_new_session=True,
    ) as process:
        try:
            output, _ = process.communicate(timeout=timeout)
        finally:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, argv)
    return output


def gh(path, *options):
    return command(
        ["gh", "api", "--hostname", "github.com", *options, path], timeout=60
    )


def verify_run(run, attempt, revision):
    metadata = strict_json(
        gh(f"{GH_REPO}/actions/runs/{run}/attempts/{attempt}")
    )
    expected = {
        "id": run,
        "run_attempt": attempt,
        "head_sha": revision,
        "event": "workflow_dispatch",
        "path": WORKFLOW,
        "conclusion": "success",
    }
    for key, value in expected.items():
        require(metadata.get(key) == value, f"GitHub run {key} differs")
    for key in ("repository", "head_repository"):
        require(
            metadata[key]["full_name"] == REPOSITORY,
            f"GitHub run {key} differs",
        )


def artifacts(run, names):
    path = f"{GH_REPO}/actions/runs/{run}/artifacts?per_page=100"
    pages = strict_json(gh(path, "--paginate", "--slurp"))
    found = {}
    for row in (row for page in pages for row in page["artifacts"]):
        name, size = row["name"], row["size_in_bytes"]
        if name not in names:
            continue
        require(
            row["workflow_run"]["id"] == run
            and row["expired"] is False
            and name not in found
            and type(size) is int
            and size > 0,
            f"Invalid GitHub artifact {name}",
        )
        found[name] = row
    require(found.keys() == names, "Release artifacts missing from run")
    return found


def download_receipt(artifact):
    limit = 1024**2
    require(artifact["size_in_bytes"] < limit, "Release receipt ZIP too large")
    data = gh(f"{GH_REPO}/actions/artifacts/{int(artifact['id'])}/zip")
    with ZipFile(io.BytesIO(data)) as archive:
        entry = archive.getinfo("release-receipt.json")
        require(entry.file_size < limit, "Release receipt too large")
        return strict_json(archive.read(entry))


def download(run, name, directory):
    repo = f"github.com/{REPOSITORY}"
    argv = ["gh", "run", "download", str(run), "-R", repo]
    command(
        [*argv, "-n", name, "-D", str(directory)], timeout=1200, capture=False
    )


def receipt_images(receipt, source, run, attempt, inventory):
    expected = source | {
        "schema_version": 1,
        "run_id": str(run),
        "run_attempt": str(attempt),
    }
    for key, value in expected.items():
        require(receipt.get(key) == value, f"Release receipt {key} differs")
    images = receipt["images"]
    require(images.keys() == inventory.keys(), "Release receipt roles differ")
    for role, item in inventory.items():
        row = images[role]
        release_oci.valid_digest(row["amd64_manifest"])
        if "pin" in item:
            require(
                row["pin"] == item["pin"],
                f"Receipt source pin differs for {role}",
            )
        else:
            require(
                row["oci_artifact"] == f"release-oci-{attempt}-{role}",
                f"Receipt OCI artifact differs for {role}",
            )
    return images


def canonical_pin(pin):
    require(container_inventory.PIN.fullmatch(pin), f"Invalid image pin {pin}")
    name, digest = pin.rsplit("@", 1)
    prefix, slash, leaf = name.rpartition("/")
    repo = prefix + slash + leaf.split(":", 1)[0]
    if repo.startswith("index.docker.io/"):
        repo = "docker.io/" + repo.removeprefix("index.docker.io/")
    host = repo.split("/")[0]
    if "/" not in repo or not (
        "." in host or ":" in host or host == "localhost"
    ):
        repo = f"docker.io/{repo}"
    if repo.startswith("docker.io/") and repo.count("/") == 1:
        repo = repo.replace("docker.io/", "docker.io/library/", 1)
    return f"{repo}@{digest}"


def verified_export(layout, digest):
    image = release_oci.inspect_export(layout)
    descriptor = image.descriptor
    require(
        descriptor["digest"] == digest, "OCI manifest differs from receipt"
    )
    require(
        strict_json((layout / "oci-layout").read_bytes())
        == {"imageLayoutVersion": "1.0.0"},
        "Invalid OCI layout version",
    )
    blobs = Path("blobs/sha256")
    files = [blobs / digest[7:], blobs / image.config_digest[7:]]
    for layer in image.manifest["layers"]:
        layer_digest = release_oci.valid_digest(layer["digest"])
        path = blobs / layer_digest[7:]
        with (layout / path).open("rb") as stream:
            require(
                os.fstat(stream.fileno()).st_size == layer["size"]
                and hashlib.file_digest(stream, "sha256").hexdigest()
                == layer_digest[7:],
                "OCI layer differs from manifest",
            )
        files.append(path)
    return layout, descriptor, files


def pod_images(workloads):
    for row in workloads:
        spec = row.get("spec", {})
        if row["kind"] == "CronJob":
            spec = spec["jobTemplate"]["spec"]
        spec = spec.get("template", {}).get("spec", spec)
        name = row["metadata"]["name"]
        for group in ("containers", "initContainers", "ephemeralContainers"):
            for container in spec.get(group, []):
                yield name, container


def runtime_command(tool, *args):
    endpoint = os.environ["K3S_RUNTIME_ENDPOINT"]
    require(endpoint.startswith("unix:///"), "Expected a local CRI endpoint")
    if tool == "crictl":
        return ["k3s", tool, "--runtime-endpoint", endpoint, *args]
    socket = endpoint.removeprefix("unix://")
    return ["k3s", "ctr", "--address", socket, "-n", "k8s.io", *args]


def local_manifest(digest):
    raw = command(runtime_command("ctr", "content", "get", digest), timeout=30)
    return release_oci.checked_json(raw, digest)


def local_config_digest(digest):
    manifest = local_manifest(digest)
    if "manifests" in manifest:
        digest = release_oci.amd64_child(manifest)
        manifest = local_manifest(digest)
    return digest, manifest["config"]["digest"]


def catalog_image_matches(digest, recorded):
    child, config = local_config_digest(digest)
    if recorded in (digest, child, config):
        return True
    # Docker may have recorded the enclosing OCI index of a staged child.
    try:
        index = local_manifest(recorded)
        return "manifests" in index and release_oci.amd64_child(index) == child
    except (subprocess.CalledProcessError, ValueError):
        return False


def verify_catalog(reference, workloads):
    config = load_config(Path(os.environ["K3S_CATALOG_CONFIG"]))
    plan = strict_json(Path(os.environ["K3S_CATALOG_PLAN"]).read_bytes())
    context = execution.load_context(config, plan, repo_root=Path.cwd())
    identities = {
        env["value"]
        for _, container in pod_images(workloads)
        if container["name"] == "conversation-api"
        for env in container.get("env", [])
        if env["name"] == "SEARCH_API_MANIFEST_SHA256"
    }
    require(
        identities == {plan["manifest_sha256"]},
        "Catalog bundle differs from render",
    )
    recorded = execution.load_images(context)["opensearch-search"]["image_id"]
    digest = reference.split("@")[1]
    require(
        catalog_image_matches(digest, recorded),
        "Catalog image identity differs",
    )
    readback({reference: "opensearch-search"})


def verify_local_image(role, pin, bake, tree, workloads):
    def read_source(path):
        return subprocess.check_output(
            ["git", "show", f"{tree}:{path}"], timeout=10
        )

    try:
        _, config_digest = local_config_digest(pin.rsplit("@", 1)[1])
        config = local_manifest(config_digest)
        release_oci.require_amd64(config)
        labels = config["config"].get("Labels") or {}
        expected = image_recipes.recipe_identity(
            Path(), bake, role, read_source=read_source
        )
        label = labels.get(image_recipes.RECIPE_LABEL)
        require(
            label == expected,
            "recipe label differs" if label else "recipe label is missing",
        )
        readback({pin: role})
    except READ_ERRORS as error:
        if role == "opensearch-search" and "K3S_CATALOG_PLAN" in os.environ:
            verify_catalog(pin, workloads)
            return "catalog"
        raise ValueError(f"{role}: {pin}: {error}") from None
    return "local"


def classify(workloads, inventory, images, run, tree):
    bake = strict_json(image_recipes.BAKE.read_bytes())
    evidence, scanned = [], {}
    for workload, container in pod_images(workloads):
        name = container["name"]
        role = workload if name == "private-files" else name
        scan_role = ROLES.get(role, role)
        reference = container["image"]
        pin = canonical_pin(reference)
        item = inventory.get(scan_role, {})
        record = images.get(scan_role, {})
        if "pin" in item:
            require(
                item["path"] == str(container_inventory.CHART)
                and pin == canonical_pin(item["pin"]),
                f"{role}: image differs from the chart pin",
            )
            admission = "upstream"
        elif pin.rsplit("@", 1)[1] == record.get("amd64_manifest"):
            admission = "scanned"
            scanned[pin] = scan_role
        else:
            require(
                scan_role in inventory, f"{role}: no reviewed image recipe"
            )
            admission = verify_local_image(
                scan_role, pin, bake, tree, workloads
            )
        evidence.append(
            {
                "workload": workload,
                "container": name,
                "role": role,
                "image": reference,
                "admission": admission,
                "receipt": run
                if record and admission in {"scanned", "upstream"}
                else "none",
            }
        )
    require(evidence, "Release render has no images")
    return evidence, scanned


def check_store(store):
    argv = [sys.executable, "-I", "-B", IMAGE_GUARD, "check", str(store)]
    command(argv, timeout=15, capture=False)


def import_archive(archive, export, reference):
    layout, descriptor, files = export
    entry = descriptor | {
        "annotations": {"io.containerd.image.name": reference}
    }
    index = json.dumps({"schemaVersion": 2, "manifests": [entry]}).encode()
    header = tarfile.TarInfo("index.json")
    header.size = len(index)
    with tarfile.open(archive, "w") as output:
        output.addfile(header, io.BytesIO(index))
        for path in dict.fromkeys([Path("oci-layout"), *files]):
            output.add(layout / path, arcname=str(path), recursive=False)


def readback(pins):
    rows = command(runtime_command("ctr", "images", "list"), timeout=30)
    targets = {
        row.split()[0]: row.split()[2]
        for row in rows.decode().splitlines()[1:]
    }
    for reference, role in pins.items():
        require(
            targets.get(reference) == reference.split("@")[1],
            f"Imported manifest differs for {role}",
        )
        argv = runtime_command("crictl", "inspecti", reference)
        status = strict_json(command(argv, timeout=15))
        require(
            reference in status["status"]["repoDigests"],
            f"CRI image reference differs for {role}",
        )


def import_images(root, pins, exports):
    archive = root / "image.tar"
    for reference, role in pins.items():
        check_store(root)
        import_archive(archive, exports[role], reference)
        args = ["images", "import", "--platform", "linux/amd64", str(archive)]
        command(runtime_command("ctr", *args), timeout=1200, capture=False)
        archive.unlink(missing_ok=True)
    check_store(root)
    readback(pins)


def scanned_images(source, inventory, run, attempt):
    if run is None and attempt is None:
        return {}
    require(
        run and attempt and run > 0 and attempt > 0,
        "Expected a positive run ID and attempt",
    )
    verify_run(run, attempt, source["source_sha"])
    name = f"release-image-receipt-{attempt}-{source['source_sha']}"
    receipt = download_receipt(artifacts(run, {name})[name])
    return receipt_images(receipt, source, run, attempt, inventory)


def promote(workloads, *, dry_run=False):
    run, attempt = (
        int(value) if value is not None else None
        for value in (
            os.getenv("K3S_RELEASE_RUN_ID"),
            os.getenv("K3S_RELEASE_RUN_ATTEMPT"),
        )
    )
    source = release_oci.checkout_binding(
        os.environ.get("K3S_RELEASE_REVISION")
    )
    inventory = {row["name"]: row for row in container_inventory.inventory()}
    images = scanned_images(source, inventory, run, attempt)
    evidence, scanned = classify(
        workloads, inventory, images, run, source["source_tree_sha"]
    )
    check_and_stage(run, scanned, images, source, dry_run)
    return {
        **source,
        "run_id": run,
        "run_attempt": attempt,
        "images": evidence,
        "office_vm_pin": inventory.get("office-vm-edge", {}).get("pin"),
    }


def check_and_stage(run, scanned, images, source, dry_run):
    store = Path(os.environ["K3S_IMAGE_STORE"]).resolve()
    names = {role: images[role]["oci_artifact"] for role in scanned.values()}
    rows = artifacts(run, set(names.values())) if names else {}
    check_store(store)
    sizes = [row["size_in_bytes"] for row in rows.values()]
    require(
        shutil.disk_usage(store).free
        >= sum(sizes) + max(sizes, default=0) + 16 * 1024**2,
        "Insufficient space for release downloads",
    )
    require(
        release_oci.checkout_binding() == source, "Release checkout changed"
    )
    if not scanned or dry_run:
        return
    require(
        store.parent != store
        and store.parent.stat().st_dev == store.stat().st_dev,
        "Image store parent must share the store filesystem for staging",
    )
    with TemporaryDirectory(
        prefix="release-images-", dir=store.parent
    ) as directory:
        root = Path(directory)
        exports = {}
        for role, name in names.items():
            layout = root / name
            download(run, name, layout)
            exports[role] = verified_export(
                layout, images[role]["amd64_manifest"]
            )
        require(
            release_oci.checkout_binding() == source,
            "Release checkout changed",
        )
        import_images(root, scanned, exports)


def interrupt(_signal, _frame):
    raise TimeoutError("Release image promotion interrupted or timed out")


def main():
    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGALRM, interrupt)
    signal.alarm(3600)
    try:
        desired = strict_json(sys.stdin.buffer.read())
        parser = argparse.ArgumentParser(allow_abbrev=False)
        parser.add_argument("--dry-run", action="store_true")
        plan = promote(desired, dry_run=parser.parse_args().dry_run)
        print(json.dumps({"image_promotion": plan}), flush=True)
    except (BadZipFile, *READ_ERRORS) as error:
        sys.exit(f"Release image promotion: {error}")


if __name__ == "__main__":
    main()
