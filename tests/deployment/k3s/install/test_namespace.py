"""One folder and one namespace belong to one site, and to nobody else."""

import shutil
from unittest.mock import patch

import pytest

from depositarai.operations.deployment.install import namespace, run
from depositarai.operations.deployment.refresh.record import FOLDER_LABEL
from depositarai.operations.shared import kubernetes_yaml
from tests.deployment.k3s.chart.render import validate
from tests.support.private_files import private_text

from .stand_in_machine import as_new, installed, invoke, refused, render, space


@pytest.mark.parametrize(
    "theirs",
    [
        ("secret", "password-of-another"),
        ("configmap", "settings-of-another"),
        ("persistentvolumeclaim", "data-of-another"),
        # A release would delete this one.
        ("pod", "image-pull"),
    ],
)
def test_it_never_takes_a_namespace_with_other_things(
    machine, folder, file, theirs
):
    machine.objects[theirs] = {}
    reason = "the namespace depositarai has things of others"
    assert reason in refused(file, machine)
    assert not list(folder.iterdir())
    # The key in this namespace can be the key of somebody else.
    assert not machine.asked


def test_it_never_takes_the_site_of_another_folder(machine, folder, file):
    other = space(**{FOLDER_LABEL: "another"})
    machine.objects["namespace", "depositarai"] = other
    assert "has things of others" in refused(file, machine)
    assert not list(folder.iterdir())


@pytest.mark.parametrize("exists", [True, False])
def test_two_folders_never_get_one_namespace(machine, file, exists):
    """The other one is faster, after this one has looked."""
    name = "namespace", "depositarai"
    if not exists:
        del machine.objects[name]
        del machine.objects["secret", "model-key"]
        text = file.read_text().replace("    keySecret: model-key\n", "")
        file.write_text(text)

    def race():
        machine.objects[name] = space(**{FOLDER_LABEL: "another"})
        machine.owners[FOLDER_LABEL] = "another"

    machine.race = race
    status, _, _ = invoke(file)
    assert status == 1 and not machine.releases
    assert (
        machine.objects[name]["metadata"]["labels"][FOLDER_LABEL] == "another"
    )
    assert not machine.changes


def test_one_folder_serves_one_site(machine, folder, file):
    installed(file)
    files = {path: path.stat().st_mtime_ns for path in folder.rglob("*")}
    as_new(machine)
    machine.objects["namespace", "depositarai-shadow"] = space()
    reason = f"{folder} must be empty, or made for this namespace"
    with (
        patch.object(run, "NAMESPACE", "depositarai-shadow"),
        patch.object(namespace, "NAMESPACE", "depositarai-shadow"),
        patch.object(
            namespace, "SCOPE", ("--namespace", "depositarai-shadow")
        ),
    ):
        assert reason in refused(file, machine)
    machine.objects["namespace", "kube-system"]["metadata"]["uid"] = "other"
    assert reason in refused(file, machine)
    assert files == {
        path: path.stat().st_mtime_ns for path in folder.rglob("*")
    }


def test_a_stopped_claim_leaves_a_mark_before_writing_to_the_cluster(tmp_path):
    def stop(*args):
        assert (tmp_path / "mark").read_text() == "new"
        raise RuntimeError

    with patch.object(namespace, "_store", stop), pytest.raises(RuntimeError):
        namespace._claim(tmp_path, "label", None, "new")
    # The next run finds the label. A folder that kept the word `new` could
    # still go to another site.
    namespace._claim(tmp_path, "label", "label", "new")
    assert (tmp_path / "mark").read_text() == "label"


def test_a_new_cluster_gets_the_old_passwords(machine, folder, file):
    """k3s lost its database, and the person said so."""
    installed(file)
    names = machine.releases[-1][1]["inputs"]
    real = machine.real
    machine.__init__()
    machine.real = real
    machine.objects["namespace", "kube-system"]["metadata"]["uid"] = "new"
    assert "made for this namespace" in refused(file, machine)
    (folder / "mark").write_text("new")
    installed(file)
    assert machine.releases[-1][1]["inputs"] == names
    installed(file)


def test_a_new_folder_takes_a_namespace_only_if_the_person_says_so(
    machine, folder, file
):
    """After a repair, the namespace still has the Secrets of the old site."""
    machine.objects["secret", "password-of-the-old-site"] = {}
    assert "has things of others" in refused(file, machine)
    private_text(folder / "mark", "new")
    installed(file)
    labels = machine.objects["namespace", "depositarai"]["metadata"]["labels"]
    assert (folder / "mark").read_text() == labels[FOLDER_LABEL]
    # The sites in use have such a label. Another one would shut them out.
    assert len(labels[FOLDER_LABEL]) == 16
    assert ("secret", "password-of-the-old-site") in machine.objects


def test_a_lost_folder_is_not_made_again(machine, folder, file):
    installed(file)
    shutil.rmtree(folder)
    folder.mkdir(mode=0o700)
    as_new(machine)
    assert "must be empty, or made for this" in refused(file, machine)
    assert not list(folder.iterdir())


def test_the_first_folder_is_empty(machine, folder, file):
    (folder / "models").mkdir(mode=0o700)
    # A run was killed while it wrote its first file.
    (folder / f".record-{'0' * 32}").touch()
    installed(file)
    shutil.rmtree(folder)
    folder.mkdir(mode=0o700)
    (folder / "letter.txt").touch()
    as_new(machine)
    assert "must be empty" in refused(file, machine)


@pytest.mark.parametrize("name", ["dictionary", "private", "dictionary/en"])
def test_a_link_in_the_folder_is_refused(
    machine, folder, file, tmp_path, name
):
    installed(file)
    as_new(machine)
    theirs = tmp_path / "theirs"
    theirs.mkdir(mode=0o700)
    shutil.rmtree(folder / name)
    (folder / name).symlink_to(theirs)
    assert f"{folder / name} is a link" in refused(file, machine)
    assert not list(theirs.iterdir())


def test_install_disables_default_account_tokens(machine, file):
    account = machine.objects["serviceaccount", "default"]
    account["automountServiceAccountToken"] = True
    installed(file)
    assert account["automountServiceAccountToken"] is False


@pytest.mark.parametrize("name", ["library", "2027", "on"])
def test_a_site_can_have_any_namespace(machine, file, tmp_path, name):
    installed(file)
    for _, made, _ in machine.releases:
        text = render(tmp_path, made, file, name)
        assert validate(text).returncode == 0
        for row in kubernetes_yaml.objects(text):
            assert row["metadata"].get("namespace", name) == name
            claim = row.get("spec", {}).get("claimRef", {})
            assert claim.get("namespace", name) == name
        # The names of the volumes count in the whole cluster.
        assert f"name: {name}-index" in text
        assert "namespace: depositarai" not in text


def test_the_namespace_is_never_default(machine, folder, file):
    with patch.object(run, "NAMESPACE", "default"):
        assert "a namespace of its own" in refused(file, machine)
    assert not list(folder.iterdir()) and not machine.programs
