"""Exercise release admission and the containerd handoff with fixtures."""

import io
import json
import shutil
import subprocess
import sys
import tarfile
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock
from zipfile import ZipFile

import pytest

from scripts.ci import container_scope, release_oci
from scripts.ci import release_promote as gate
from tests.ci.test_release_oci import wrap, write_blob, write_index
from tests.deployment.k3s import test_release as transaction

pytestmark = pytest.mark.unit
CHECKOUT_BINDING = release_oci.checkout_binding
IMPORT_IMAGES = gate.import_images
GIT = container_scope.git
SOURCE = {
    "source_sha": "a" * 40,
    "source_tree_sha": "b" * 40,
    "bake_sha256": "sha256:" + "c" * 64,
}
OLD = "sha256:" + "d" * 64
NEW = "sha256:" + "e" * 64
UPSTREAM = "docker.io/apache/apisix@" + OLD
CHILD = "docker.io/apache/apisix@" + NEW
LAYOUT = "release-oci-2-web"
RECEIPT = f"release-image-receipt-2-{SOURCE['source_sha']}"


def workloads(*containers):
    return [
        {
            "kind": "Deployment",
            "metadata": {"name": "web"},
            "spec": {"template": {"spec": {"containers": list(containers)}}},
        }
    ]


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    source = SOURCE | {
        "source_tree_sha": GIT(Path.cwd(), "rev-parse", "HEAD^{tree}")
        .decode()
        .strip()
    }
    layout = tmp_path / "artifact"
    layer = write_blob(layout, {"fixture": "layer"})
    config = write_blob(layout, release_oci.AMD64) | {
        "mediaType": release_oci.OCI_CONFIG,
    }
    manifest = write_blob(layout, {"config": config, "layers": [layer]}) | {
        "mediaType": release_oci.OCI_MANIFEST,
    }
    write_index(layout, wrap(layout, manifest))
    ref = f"docker.io/library/web@{manifest['digest']}"
    web = {"name": "web", "image": ref}
    edge = {"name": "public-entry", "image": UPSTREAM}
    plan = workloads(deepcopy(web), deepcopy(edge))
    pins = {"amd64_manifest": NEW, "pin": UPSTREAM}
    receipt = source | {
        "schema_version": 1,
        "run_id": "123",
        "run_attempt": "2",
        "images": {
            "web": {
                "amd64_manifest": manifest["digest"],
                "oci_artifact": LAYOUT,
            },
            "public-entry": pins.copy(),
            "office-vm-edge": pins.copy(),
        },
    }
    identity = {
        "id": 123,
        "run_attempt": 2,
        "head_sha": SOURCE["source_sha"],
        "event": "workflow_dispatch",
        "path": gate.WORKFLOW,
        "conclusion": "success",
        "repository": {"full_name": gate.REPOSITORY},
        "head_repository": {"full_name": gate.REPOSITORY},
    }
    rows = [
        {
            "name": name,
            "id": i,
            "workflow_run": {"id": 123},
            "expired": False,
            "size_in_bytes": 1234,
        }
        for i, name in enumerate((LAYOUT, RECEIPT), 1)
    ]

    def gh(path, *options):
        if path.endswith("/123/attempts/2"):
            return json.dumps(identity).encode()
        if options == ("--paginate", "--slurp"):
            return json.dumps([{"artifacts": rows}]).encode()
        assert path.endswith("/artifacts/2/zip")
        data = io.BytesIO()
        with ZipFile(data, "w") as archive:
            archive.writestr("release-receipt.json", json.dumps(receipt))
        return data.getvalue()

    store = tmp_path / "store"
    store.mkdir()
    monkeypatch.setenv("K3S_RELEASE_RUN_ID", "123")
    monkeypatch.setenv("K3S_RELEASE_RUN_ATTEMPT", "2")
    monkeypatch.setenv("K3S_IMAGE_STORE", str(store))
    monkeypatch.setenv(
        "K3S_RUNTIME_ENDPOINT", "unix:///fixture/containerd.sock"
    )
    monkeypatch.setattr(gate, "gh", gh)
    monkeypatch.setattr(gate, "check_store", Mock())
    download = Mock(
        side_effect=lambda _, __, path: shutil.copytree(layout, path)
    )
    monkeypatch.setattr(gate, "download", download)
    monkeypatch.setattr(gate, "import_images", Mock())
    monkeypatch.setattr(
        release_oci, "checkout_binding", Mock(return_value=source)
    )
    inventory = [{"name": "web"}] + [
        {
            "name": name,
            "pin": UPSTREAM,
            "path": str(gate.container_inventory.CHART),
        }
        for name in receipt["images"]
        if name != "web"
    ]
    monkeypatch.setattr(
        gate.container_inventory, "inventory", lambda: inventory
    )
    return identity, rows, receipt, manifest, layout, store, plan


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("id", 111),
        ("run_attempt", 1),
        ("head_sha", "0" * 40),
        ("event", "push"),
        ("path", ".github/workflows/ci.yml"),
        ("conclusion", "failure"),
        ("repository", {"full_name": "other/repo"}),
        ("head_repository", {"full_name": "other/repo"}),
    ],
)
def test_wrong_run(fixture, key, value):
    identity, *_, plan = fixture
    identity[key] = value
    with pytest.raises(ValueError, match=f"GitHub run {key} differs"):
        gate.promote(plan)
    gate.download.assert_not_called()


def test_receipt_binding(fixture):
    _, _, receipt, *_ = fixture
    source = release_oci.checkout_binding.return_value
    for key in (
        "source_sha",
        "source_tree_sha",
        "bake_sha256",
        "run_id",
        "run_attempt",
    ):
        with pytest.raises(ValueError, match=f"Release receipt {key} differs"):
            gate.receipt_images(
                receipt | {key: ""}, source, 123, 2, receipt["images"]
            )
    with pytest.raises(ValueError, match="roles differ"):
        gate.receipt_images(
            receipt | {"images": {}}, source, 123, 2, receipt["images"]
        )


@pytest.mark.parametrize(
    "failure", ["owner", "expired", "missing", "duplicate"]
)
def test_refuses_invalid_changed_artifact(fixture, failure):
    _, rows, *_, plan = fixture
    if failure == "owner":
        rows[0]["workflow_run"]["id"] = 999
    elif failure == "expired":
        rows[0]["expired"] = True
    elif failure == "missing":
        rows.pop(0)
    else:
        rows.append(rows[0].copy())
    with pytest.raises(ValueError, match="artifact"):
        gate.promote(plan)
    gate.download.assert_not_called()


@pytest.mark.parametrize("failure", ["receipt", "render", "space", "checkout"])
def test_refuses_before_layout_download(fixture, monkeypatch, failure):
    _, _, receipt, *_, plan = fixture
    if failure == "receipt":
        receipt["images"]["public-entry"]["pin"] = CHILD
    elif failure == "render":
        plan[0]["spec"]["template"]["spec"]["containers"][1]["image"] = CHILD
    elif failure == "space":
        monkeypatch.setattr(
            shutil, "disk_usage", Mock(return_value=Mock(free=0))
        )
    else:
        release_oci.checkout_binding.side_effect = [
            release_oci.checkout_binding.return_value,
            {},
        ]
    with pytest.raises(
        ValueError, match="differs|Insufficient|checkout changed"
    ):
        gate.promote(plan)
    gate.download.assert_not_called()
    gate.import_images.assert_not_called()


def test_same_size_layer_corruption_cleans_scratch(fixture):
    *_, manifest, layout, store, plan = fixture
    [layer] = release_oci.blob(layout, manifest)["layers"]
    path = layout / "blobs/sha256" / layer["digest"][7:]
    path.write_bytes(b"x" * path.stat().st_size)
    with pytest.raises(ValueError, match="OCI layer differs"):
        gate.promote(plan)
    gate.import_images.assert_not_called()
    assert not list(store.iterdir())
    assert not list(store.parent.glob("release-images-*"))


def test_dry_run_writes_nothing(fixture):
    *_, store, plan = fixture
    evidence = gate.promote(plan, dry_run=True)
    assert [
        (r["role"], r["admission"], r["receipt"]) for r in evidence["images"]
    ] == [
        ("web", "scanned", 123),
        ("public-entry", "upstream", 123),
    ]
    assert not list(store.iterdir())
    assert not list(store.parent.glob("release-images-*"))
    gate.download.assert_not_called()
    gate.import_images.assert_not_called()


def test_promotion_cli_preserves_dry_run(fixture, monkeypatch, capsys):
    *_, store, plan = fixture
    monkeypatch.setattr(
        sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(plan).encode()))
    )
    monkeypatch.setattr(sys, "argv", ["promote", "--dry-run"])
    monkeypatch.setattr(gate.signal, "signal", Mock())
    monkeypatch.setattr(gate.signal, "alarm", Mock())
    gate.main()
    result = json.loads(capsys.readouterr().out)["image_promotion"]
    assert result["images"][0]["receipt"] == 123
    assert not list(store.iterdir())
    gate.download.assert_not_called()
    gate.import_images.assert_not_called()


@pytest.mark.parametrize("fail_import", [False, True])
def test_staged_layout_removed_on_exit(fixture, fail_import):
    *_, store, plan = fixture

    def use_layout(root, pins, exports):
        assert root.parent == store.parent
        assert set(pins.values()) == {"web"}
        assert exports["web"][0].parent == root
        assert exports["web"][0].is_dir()
        if fail_import:
            raise OSError("fixture import failure")

    gate.import_images.side_effect = use_layout
    if fail_import:
        with pytest.raises(OSError, match="fixture import failure"):
            gate.promote(plan)
    else:
        gate.promote(plan)
    gate.download.assert_called_once()
    assert gate.download.call_args.args[1] == LAYOUT
    gate.import_images.assert_called_once()
    assert not list(store.iterdir())
    assert not list(store.parent.glob("release-images-*"))


@pytest.mark.parametrize("reference", [f"example.test/apisix@{OLD}", CHILD])
def test_upstream_must_match_the_target_chart_pin(fixture, reference):
    *_, plan = fixture
    plan[0]["spec"]["template"]["spec"]["containers"][1]["image"] = reference
    with pytest.raises(
        ValueError, match="public-entry.*differs from the chart pin"
    ):
        gate.promote(plan)
    gate.download.assert_not_called()
    gate.import_images.assert_not_called()


def test_layout_manifest_must_match_receipt(fixture):
    _, _, receipt, *_, plan = fixture
    receipt["images"]["web"]["amd64_manifest"] = OLD
    plan[0]["spec"]["template"]["spec"]["containers"][0]["image"] = (
        f"docker.io/library/web@{OLD}"
    )
    with pytest.raises(ValueError, match="OCI manifest differs from receipt"):
        gate.promote(plan)
    gate.download.assert_called_once()
    gate.import_images.assert_not_called()


def commit(repo):
    GIT(repo, "add", ".")
    GIT(
        repo,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.test",
        "-c",
        "core.hooksPath=/dev/null",
        "commit",
        "-qm",
        "fixture",
    )
    return GIT(repo, "rev-parse", "HEAD").decode().strip()


def stage_local(tmp_path, monkeypatch, labels, *, name="web", present=True):
    config = write_blob(
        tmp_path, release_oci.AMD64 | {"config": {"Labels": labels}}
    )
    manifest = write_blob(tmp_path, {"config": config})
    ref = f"docker.io/library/{name}@{manifest['digest']}"

    def command(argv, **_):
        if argv[-1] == "list":
            row = f"{ref} manifest {manifest['digest']}\n" if present else ""
            return f"REF TYPE DIGEST\n{row}".encode()
        if "inspecti" in argv:
            return json.dumps({"status": {"repoDigests": [ref]}}).encode()
        assert argv[-3:-1] == ["content", "get"]
        return (tmp_path / "blobs/sha256" / argv[-1][7:]).read_bytes()

    monkeypatch.setattr(gate, "command", command)
    return ref


@pytest.mark.parametrize(
    "case", ["correct", "missing", "foreign", "stale", "absent"]
)
def test_local_image_requires_exact_reference_and_recipe_label(
    fixture, monkeypatch, tmp_path, case
):
    *_, plan = fixture
    bake = json.loads(gate.image_recipes.BAKE.read_bytes())
    label = gate.image_recipes.RECIPE_LABEL
    target = gate.image_recipes.recipe_identity(Path.cwd(), bake, "web")
    other = gate.image_recipes.recipe_identity(Path.cwd(), bake, "public-edge")
    labels = {
        "correct": {label: target},
        "missing": {},
        "foreign": {label: other},
        "stale": {label: "0" * 64},
        "absent": {label: target},
    }[case]
    ref = stage_local(tmp_path, monkeypatch, labels, present=case != "absent")
    plan[0]["spec"]["template"]["spec"]["containers"][0]["image"] = ref

    if case == "correct":
        result = gate.promote(plan)["images"][0]
        assert (result["image"], result["admission"], result["receipt"]) == (
            ref,
            "local",
            "none",
        )
    else:
        reason = "manifest differs" if case == "absent" else "recipe label"
        with pytest.raises(ValueError, match=f"web.*{reason}"):
            gate.promote(plan)
    gate.download.assert_not_called()
    gate.import_images.assert_not_called()


def test_untracked_copy_cannot_supply_an_input_missing_from_the_target_tree(
    fixture, monkeypatch, tmp_path
):
    *_, plan = fixture
    checkout = Path(gate.__file__).resolve().parents[2]
    repo = tmp_path / "source"
    GIT(tmp_path, "clone", "--shared", "-q", str(checkout), str(repo))
    monkeypatch.chdir(repo)
    monkeypatch.setattr(release_oci, "checkout_binding", CHECKOUT_BINDING)
    monkeypatch.delenv("K3S_RELEASE_RUN_ID")
    monkeypatch.delenv("K3S_RELEASE_RUN_ATTEMPT")
    bake = json.loads(gate.image_recipes.BAKE.read_bytes())
    label = gate.image_recipes.recipe_identity(repo, bake, "web")
    ref = stage_local(
        tmp_path, monkeypatch, {gate.image_recipes.RECIPE_LABEL: label}
    )
    plan[0]["spec"]["template"]["spec"]["containers"][0]["image"] = ref

    path = repo / "search/web/app.py"
    raw = path.read_bytes()
    path.unlink()
    target = commit(repo)
    path.write_bytes(raw)
    monkeypatch.setenv("K3S_RELEASE_REVISION", target)
    with pytest.raises(ValueError, match=r"web.*git.*search/web/app.py"):
        gate.promote(plan)
    gate.import_images.assert_not_called()


def release_runtime(pin, monkeypatch):
    api = {"name": "conversation-api"}
    monkeypatch.setattr(gate.container_inventory, "inventory", lambda: [api])
    fake = transaction.FakeCommands("helm-first")
    fake.applied = transaction.deployment(transaction.release.API, pin)
    receipts = []
    fake.image_admission = lambda workloads: receipts.append(
        gate.promote(workloads)
    )
    return fake, receipts


def test_retries_same_release_after_journal_write_fails(
    fixture, monkeypatch, tmp_path
):
    _, rows, receipt, manifest, *_ = fixture
    api = "conversation-api"
    layout = LAYOUT.removesuffix("web") + api
    rows[0]["name"] = layout
    receipt["images"] = {
        api: receipt["images"]["web"] | {"oci_artifact": layout}
    }
    pin = f"docker.io/library/{api}@{manifest['digest']}"
    fake, receipts = release_runtime(pin, monkeypatch)
    runner = transaction.ReleaseTests()
    _, code, _, error = runner.run_at(
        fake,
        tmp_path,
        revisions=(transaction.BASELINE["revision"], SOURCE["source_sha"]),
        journal_error=OSError("fixture journal failure"),
    )
    assert (
        code == 1
        and "Helm upgraded but refresh binding update failed" in error
    )
    assert fake.current["version"] == 7
    assert fake.live_slot == transaction.SLOT
    assert transaction.release._api_image(fake.live[transaction.ROUTED]) == pin
    assert (
        fake.binding["active"]["revision"] == transaction.BASELINE["revision"]
    )

    _, code, _, error = runner.run_at(
        fake,
        tmp_path,
        revisions=(transaction.BASELINE["revision"], SOURCE["source_sha"]),
    )
    assert code == 0, error
    assert fake.current["version"] == 8
    assert fake.live_slot == transaction.SLOT
    assert fake.binding["active"]["revision"] == SOURCE["source_sha"]
    assert [result["images"][0]["receipt"] for result in receipts] == [
        123,
        123,
    ]
    assert gate.import_images.call_count == 2


@pytest.mark.usefixtures("fixture")
def test_releases_an_older_checkout_through_the_release_transaction(
    monkeypatch, tmp_path
):
    repo = tmp_path / "source"
    checkout = Path(gate.__file__).resolve().parents[2]
    GIT(tmp_path, "clone", "--shared", "-q", str(checkout), str(repo))
    monkeypatch.chdir(repo)
    monkeypatch.setattr(release_oci, "checkout_binding", CHECKOUT_BINDING)
    monkeypatch.delenv("K3S_RELEASE_RUN_ID")
    monkeypatch.delenv("K3S_RELEASE_RUN_ATTEMPT")
    old = GIT(repo, "rev-parse", "HEAD").decode().strip()
    bake = json.loads(gate.image_recipes.BAKE.read_bytes())
    api = "conversation-api"
    label = gate.image_recipes.recipe_identity(repo, bake, api)
    pin = stage_local(
        tmp_path,
        monkeypatch,
        {gate.image_recipes.RECIPE_LABEL: label},
        name=api,
    )
    fake, receipts = release_runtime(pin, monkeypatch)
    with (repo / "search/api/worker.py").open("a") as stream:
        stream.write("\n# newer image inputs\n")
    newer = commit(repo)
    monkeypatch.setenv("K3S_RELEASE_REVISION", newer)
    with pytest.raises(ValueError, match=f"{api}.*recipe label"):
        gate.promote([fake.applied])

    # Release the verified older checkout as a new Helm revision.
    GIT(repo, "checkout", "--detach", "-q", old)
    fake.answers = [
        transaction.VERSION | {"revision": newer},
        transaction.VERSION | {"revision": old},
    ]
    _, code, _, error = transaction.ReleaseTests().run_at(
        fake, tmp_path, revisions=(newer, old)
    )
    assert code == 0, error
    assert fake.current["version"] == 7
    assert fake.live_slot == transaction.SLOT
    assert transaction.release._api_image(fake.live[transaction.ROUTED]) == pin
    assert fake.binding["active"]["revision"] == old
    [result] = receipts
    assert result["source_sha"] == old
    assert result["images"][0]["receipt"] == "none"
    assert result["images"][0]["admission"] == "local"
    gate.download.assert_not_called()
    gate.import_images.assert_not_called()


@pytest.mark.parametrize("failure", [None, "manifest", "CRI"])
def test_import_original_bytes_and_check_containerd(
    tmp_path, fixture, monkeypatch, failure
):
    *_, manifest, layout, _, _ = fixture
    digest = manifest["digest"]
    ref = f"docker.io/library/web@{digest}"
    monkeypatch.setenv(
        "K3S_RUNTIME_ENDPOINT", "unix:///fixture/containerd.sock"
    )
    imported = []

    def command(argv, **_):
        operation = (
            argv[argv.index("images") + 1] if "images" in argv else "cri"
        )
        if operation == "list":
            target = OLD if failure == "manifest" else digest
            return f"REF TYPE DIGEST\n{ref} manifest {target}\n".encode()
        if operation == "cri":
            return json.dumps(
                {"status": {"repoDigests": [] if failure == "CRI" else [ref]}}
            ).encode()
        assert operation == "import" and argv[-3:-1] == [
            "--platform",
            "linux/amd64",
        ]
        with tarfile.open(argv[-1]) as archive:
            [entry] = json.load(archive.extractfile("index.json"))["manifests"]
            assert entry["annotations"]["io.containerd.image.name"] == ref
            path = f"blobs/sha256/{entry['digest'][7:]}"
            assert (
                archive.extractfile(path).read()
                == (layout / path).read_bytes()
            )
            assert entry["digest"] == digest
        imported.append(ref)
        return None

    monkeypatch.setattr(gate, "command", command)
    args = (
        tmp_path,
        {ref: "web"},
        {"web": gate.verified_export(layout, digest)},
    )
    gate.import_images.side_effect = IMPORT_IMAGES
    if failure:
        with pytest.raises(ValueError, match=failure):
            gate.import_images(*args)
    else:
        gate.import_images(*args)
    assert imported == [ref]


@pytest.mark.parametrize("identity", ["config", "index", "index-to-child"])
def test_catalog_exception_uses_bound_local_image(
    monkeypatch, tmp_path, identity
):
    data = json.dumps({"config": {"digest": OLD}}).encode()
    child = release_oci.sha256(data)
    index_data = json.dumps(
        {
            "manifests": [
                {
                    "digest": child,
                    "mediaType": release_oci.OCI_MANIFEST,
                    "platform": release_oci.AMD64,
                }
            ]
        }
    ).encode()
    index = release_oci.sha256(index_data)
    digest = index if identity == "index" else child
    reference = f"docker.io/library/catalog@{digest}"
    api = {
        "name": "conversation-api",
        "image": CHILD,
        "env": [
            {"name": "SEARCH_API_MANIFEST_SHA256", "value": "bundle"},
        ],
    }
    candidate = workloads(
        {"name": "opensearch-search", "image": reference}, api
    )
    path = tmp_path / "catalog.json"
    path.write_text('{"manifest_sha256":"bundle"}')
    monkeypatch.setenv("K3S_CATALOG_PLAN", str(path))
    monkeypatch.setenv("K3S_CATALOG_CONFIG", str(path))
    monkeypatch.setenv(
        "K3S_RUNTIME_ENDPOINT", "unix:///fixture/containerd.sock"
    )
    monkeypatch.setattr(gate, "load_config", Mock())
    monkeypatch.setattr(gate.execution, "load_context", Mock())
    recorded = OLD if identity == "config" else index
    load = Mock(return_value={"opensearch-search": {"image_id": recorded}})
    monkeypatch.setattr(gate.execution, "load_images", load)
    monkeypatch.setattr(gate, "readback", Mock())
    content = {child: data, index: index_data}

    def command(argv, **_):
        if argv[-1] not in content:
            raise subprocess.CalledProcessError(1, argv)
        return content[argv[-1]]

    monkeypatch.setattr(gate, "command", command)
    evidence, scanned = gate.classify(
        candidate,
        {"opensearch-search": {}, "conversation-api": {}},
        {"conversation-api": {"amd64_manifest": NEW}},
        123,
        SOURCE["source_tree_sha"],
    )
    assert evidence[0]["admission"] == "catalog"
    assert scanned == {CHILD: "conversation-api"}
    gate.readback.assert_called_once_with({reference: "opensearch-search"})
    path.write_text('{"manifest_sha256":"wrong bundle"}')
    with pytest.raises(ValueError, match="Catalog bundle differs"):
        gate.verify_catalog(reference, candidate)
    path.write_text('{"manifest_sha256":"bundle"}')
    load.return_value["opensearch-search"]["image_id"] = NEW
    with pytest.raises(ValueError, match="Catalog image identity"):
        gate.verify_catalog(reference, candidate)


def test_command_timeout_kills_process_group(monkeypatch):
    child = Mock()
    child.__enter__ = Mock(return_value=child)
    child.__exit__ = Mock(return_value=False)
    child.communicate.side_effect = subprocess.TimeoutExpired("download", 1)
    popen, kill = Mock(return_value=child), Mock()
    monkeypatch.setattr(gate.subprocess, "Popen", popen)
    monkeypatch.setattr(gate.os, "killpg", kill)
    with pytest.raises(subprocess.TimeoutExpired):
        gate.command(["download"], timeout=1)
    assert popen.call_args.kwargs["start_new_session"]
    kill.assert_called_once_with(child.pid, gate.signal.SIGKILL)
