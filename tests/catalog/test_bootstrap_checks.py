"""Exercise the checks used by the catalog bootstrap with local fixtures."""

import json
import os
import runpy
import stat
from pathlib import Path

import pytest

from search.operations.catalog import bootstrap_checks

pytestmark = pytest.mark.unit


@pytest.fixture
def pristine_root(tmp_path):
    (tmp_path / ".depositar-catalog-root").touch()
    for name in (
        "opensearch/data",
        "opensearch/dictionary",
        "opensearch/config",
        "ollama/models",
        "state",
        ".snap",
    ):
        (tmp_path / name).mkdir(parents=True)
    lock = tmp_path / "state/operations.lock"
    lock.touch()
    lock.chmod(0o600)
    return tmp_path


def test_pristine_state_accepts_snapshot_directory(pristine_root):
    bootstrap_checks.main(
        ["pristine-state", str(pristine_root), str(os.getuid())]
    )


@pytest.mark.parametrize(
    ("change", "diagnostic"),
    [
        ("snapshot", "allowlisted snapshot entry is not a directory"),
        ("inventory", r"entries changed .*extras=\['unexpected'\]"),
        ("data", "service state is not empty"),
        ("lock", "operations lock metadata is unsafe"),
    ],
)
def test_pristine_state_refuses_prior_or_unsafe_state(
    pristine_root, change, diagnostic
):
    snapshot = pristine_root / ".snap"
    if change == "snapshot":
        snapshot.rmdir()
        snapshot.symlink_to(pristine_root / "state", target_is_directory=True)
    elif change == "inventory":
        (pristine_root / "unexpected").touch()
    elif change == "data":
        (pristine_root / "opensearch/data/segment").touch()
    else:
        (pristine_root / "state/operations.lock").chmod(0o644)

    with pytest.raises(SystemExit, match=diagnostic):
        bootstrap_checks.main(
            ["pristine-state", str(pristine_root), str(os.getuid())]
        )


def test_pristine_state_reports_an_unreadable_root(tmp_path):
    root = tmp_path / "missing"
    with pytest.raises(SystemExit, match=r"cannot inspect .*/missing"):
        bootstrap_checks.main(["pristine-state", str(root), str(os.getuid())])


def test_rendered_users_pass_hash_validation(tmp_path):
    template = tmp_path / "template.yml"
    users = tmp_path / "internal_users.yml"
    template.write_text('admin:\n  hash: "__ADMIN_HASH__"\n', encoding="utf-8")
    password_hash = "$2y$12$" + "." * 53

    bootstrap_checks.main(
        ["render-users", str(template), str(users), password_hash]
    )
    assert users.read_text(encoding="utf-8") == (
        f'admin:\n  hash: "{password_hash}"\n'
    )
    bootstrap_checks.main(["validate-users", str(users)])


@pytest.mark.parametrize("placeholder_count", [0, 2])
def test_render_users_requires_one_placeholder(tmp_path, placeholder_count):
    template = tmp_path / "template.yml"
    users = tmp_path / "internal_users.yml"
    template.write_text("__ADMIN_HASH__" * placeholder_count, encoding="utf-8")

    with pytest.raises(
        SystemExit, match="invalid internal_users.yml template"
    ):
        bootstrap_checks.main(
            ["render-users", str(template), str(users), "fixture"]
        )
    assert not users.exists()


@pytest.mark.parametrize("hash_count", [0, 2])
def test_validate_users_requires_one_bcrypt_12_hash(tmp_path, hash_count):
    users = tmp_path / "internal_users.yml"
    password_hash = "$2y$12$" + "." * 53
    users.write_text(
        f'hash: "{password_hash}"\n' * hash_count, encoding="utf-8"
    )

    with pytest.raises(SystemExit, match="must contain one BCrypt-12 hash"):
        bootstrap_checks.main(["validate-users", str(users)])


def test_validate_image_prints_the_verified_id(capsys, monkeypatch):
    image_id = "sha256:" + "a" * 64
    metadata = json.dumps({"id": image_id, "revision": "fixture"})
    script = Path(bootstrap_checks.__file__)
    monkeypatch.setattr(
        "sys.argv",
        [str(script), "validate-image", "image:fixture", image_id, metadata],
    )
    runpy.run_path(str(script), run_name="__main__")
    assert capsys.readouterr().out == image_id + "\n"


@pytest.mark.parametrize("change", ["revision", "identity", "duplicate"])
def test_validate_image_refuses_unbound_or_ambiguous_images(change, capsys):
    image_id = "sha256:" + "a" * 64
    inspected_id = "sha256:" + "b" * 64 if change == "identity" else image_id
    revision = "other" if change == "revision" else "fixture"
    metadata = json.dumps({"id": inspected_id, "revision": revision})
    if change == "duplicate":
        metadata = metadata[:-1] + ', "revision": "fixture"}'

    with pytest.raises(
        SystemExit, match="password-hash image provenance mismatch"
    ):
        bootstrap_checks.main(
            ["validate-image", "image:fixture", image_id, metadata]
        )
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    ("change", "diagnostic"),
    [
        (None, ""),
        ("directory", "unsafe directory"),
        ("mode", "unsafe file"),
        ("symlink", "symlink is forbidden"),
        ("fifo", "special file is forbidden"),
        ("extra", r"model tree is not exact; extras=\['extra'\]"),
        (
            "missing",
            r"model tree is not exact; extras=\[\], missing=\['v/model'\]",
        ),
    ],
)
def test_verify_model_tree_checks_inventory_and_metadata(
    tmp_path, change, diagnostic
):
    tmp_path.chmod(0o700)
    directory = tmp_path / "v"
    directory.mkdir(mode=0o700)
    model_file = directory / "model"
    model_file.touch(mode=0o400)
    if change == "directory":
        directory.chmod(0o755)
    elif change == "mode":
        model_file.chmod(0o644)
    elif change == "symlink":
        (tmp_path / "link").symlink_to(model_file)
    elif change == "fifo":
        os.mkfifo(tmp_path / "pipe")
    elif change == "extra":
        (tmp_path / "extra").touch(mode=0o400)
    elif change == "missing":
        model_file.unlink()

    arguments = [
        "verify-model-tree",
        str(tmp_path),
        str(os.getuid()),
        "v/model",
    ]
    if diagnostic:
        with pytest.raises(SystemExit, match=diagnostic):
            bootstrap_checks.main(arguments)
    else:
        bootstrap_checks.main(arguments)


def test_private_directory_converges_only_for_its_owner(tmp_path):
    tmp_path.chmod(0o755)
    uid = os.getuid()
    with pytest.raises(SystemExit, match="private catalog path is unsafe"):
        bootstrap_checks.main(
            ["private-directory", str(tmp_path), str(uid + 1)]
        )
    assert stat.S_IMODE(tmp_path.stat().st_mode) == 0o755

    bootstrap_checks.main(["private-directory", str(tmp_path), str(uid)])
    assert stat.S_IMODE(tmp_path.stat().st_mode) == 0o700
