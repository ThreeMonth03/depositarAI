"""Run the command on a stand-in for the cluster and all downloads.

Helm is real: it merges the settings, and renders what a release would install.
"""

import base64
import copy
import io
import itertools
import json
import os
import shutil
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from depositarai import private_io
from depositarai.operations import cli
from depositarai.operations.catalog.access import BINDING_NAME, SECRET_NAME
from depositarai.operations.deployment.install import catalog, inputs, run
from depositarai.operations.deployment.refresh.record import SLOT
from depositarai.operations.shared.tls import expiry
from depositarai.secrets import read_secret
from depositarai.serialization import compact_json
from tests.deployment.k3s.test_chart import (
    CHART,
    DEPLOY,
    FIXTURE,
    KUBERNETES_VERSION,
    assert_restricted,
    validate,
)
from tests.support.handbook import commands_under

EXAMPLE = DEPLOY / "k3s/my-site.yaml"
REVISION = "c" * 40
RECORD = {
    "bundle_id": "1" * 64,
    "manifest": "2" * 64,
    "documents": 2,
    "chunks": 3,
}
# What a release adds to the values, as the release script does it
RELEASE = {
    "sourceRevision": REVISION,
    "images": yaml.safe_load(FIXTURE.read_text())["images"],
    "inputs": {"gatewaySettings": "gateway", "sessionsSettings": "sessions"},
}
# Each way in which Kubernetes lets something outside the machine come in
OUTSIDE = (
    "kind: ingress",
    "nodeport",
    "loadbalancer",
    "externalips",
    "hostport",
    "hostnetwork",
)


def space(**labels):
    """Return a namespace as Kubernetes shows it."""
    known = {"kubernetes.io/metadata.name": "depositarai", **labels}
    return {"metadata": {"labels": known}}


class Machine:
    """Answer kubectl, Helm and the shell as a new machine would."""

    def __init__(self):
        here = Path("/etc/machine-id").read_text().strip()
        status = {"nodeInfo": {"machineID": here}}
        self.nodes = [{"metadata": {"name": "node-1"}, "status": status}]
        self.objects = {
            ("namespace", "kube-system"): {"metadata": {"uid": "cluster-1"}},
            ("namespace", "depositarai"): space(),
            # Kubernetes puts these two into each namespace.
            ("configmap", "kube-root-ca.crt"): {},
            ("serviceaccount", "default"): {},
            # The page stores the key before the installation.
            ("secret", "model-key"): {"data": {"key": "a2V5"}},
        }
        self.owners = {}  # of each label of the namespace
        self.helm = []  # the status of each revision of the release
        self.values = {}
        self.releases = []
        self.changes = []
        self.programs = []
        self.record = RECORD
        self.fails = False
        self.real = subprocess.run
        self.before = lambda: None
        self.race = lambda: None

    def run(self, words, **options):
        words = [str(word) for word in words]
        self.before()
        self.programs.append(words)
        if words[0] in {"openssl", "kubeconform"} or "template" in words:
            return self.real(words, **options)
        if words[0] == "bash":
            words = words[1:]
        name = Path(words[0]).stem.replace("-", "_")
        answer = getattr(self, f"{name}_")(words, options)
        return subprocess.CompletedProcess(words, 0, answer)

    def htpasswd_(self, words, options):
        assert words[1:] == ["-niBC", "12", "admin"]
        assert len(options["input"]) == 64
        return f"admin:$2y$12${'h' * 53}\n\n"

    def install_common_(self, words, _options):
        Path(words[-1]).write_text("weights")

    def helm_(self, words, _options):
        """Keep the revisions of one release, as Helm does it."""
        action, *rest = words[3:]
        if action == "get":
            assert rest[:2] == ["values", "depositarai"]
            return json.dumps(self.values).encode()
        rows = [
            {"name": "depositarai", "revision": number, "status": status}
            for number, status in enumerate(self.helm, 1)
        ]
        if action == "list":
            return json.dumps(rows[-1:]).encode()
        assert rest[0] == "depositarai"
        if action == "history":
            return json.dumps(rows).encode()
        self.changes.append(action)
        if action == "uninstall":
            self.helm = []
            for kind, name in [*self.objects]:
                if kind in {"service", "deployment"}:
                    del self.objects[kind, name]
        else:
            assert (action, self.helm[int(rest[1]) - 1]) == (
                "rollback",
                "deployed",
            )
            self.helm = ["superseded"] * len(self.helm) + ["deployed"]
        return b""

    def kubectl_(self, words, _options):
        assert words[1] == "--namespace"
        action, *rest = words[3:]
        return getattr(self, action.replace("-", "_"))(rest)

    def api_resources(self, _words):
        return b"configmaps\nevents\npersistentvolumeclaims\npods\nsecrets\n"

    def apply(self, words):
        owner = words[1].partition("=")[2]
        assert words[0] == "--server-side"
        for row in json.loads(Path(words[-1]).read_text())["items"]:
            key = row["kind"].lower(), row["metadata"]["name"]
            if key[0] == "namespace":
                self.race()
                [label] = row["metadata"]["labels"].items()
                labels = self.objects.setdefault(key, space())["metadata"]
                owns = self.owners.setdefault(label[0], owner) == owner
                if not owns and labels["labels"].get(label[0]) != label[1]:
                    # Another owner of this label set another value.
                    raise subprocess.CalledProcessError(1, words)
                labels["labels"].update([label])
            else:
                self.objects[key] = row
            self.changes.append(key)
        return b""

    def get(self, words):
        what, output = words[: words.index("--ignore-not-found")], words[-1]
        if what == ["nodes"]:
            return json.dumps({"items": self.nodes}).encode()
        if output == "name" and len(what) == 1:
            assert "events" not in what[0]
            return "\n".join(
                f"{kind}/{name}"
                for kind, name in self.objects
                if kind != "namespace"
            ).encode()
        row = self.objects.get(tuple(what))
        if row is None:
            return b""
        if output.startswith("jsonpath={.data."):
            return row["data"].get(output[16:-1], "").encode()
        return json.dumps(row).encode()

    def k3s_release_(self, words, options):
        assert words[1] == "--only-given" and options["check"]
        # The folder stays locked as long as this program runs.
        assert options["pass_fds"]
        made = json.loads(Path(words[6]).read_text())
        if self.fails:
            raise subprocess.CalledProcessError(1, words)
        # Helm refuses another release while one is pending.
        assert self.helm[-1:] in ([], ["deployed"])
        status = "pending-upgrade" if self.helm else "pending-install"
        self.helm.append(status)
        self.before()
        self.releases.append((words[2:5], made, words[-1]))
        self.values = made
        services = ["opensearch-search", "filtered-embedding"]
        if not made.get("onlyIndex"):
            services.append("conversation-api")
        for name in services:
            spec = {"clusterIP": "172.20.0.2", "selector": {SLOT: "seed"}}
            self.objects["service", name] = {"spec": spec}
        container = {"image": "ollama", "env": [{"name": "A", "value": "1"}]}
        spec = {"template": {"spec": {"containers": [container]}}}
        self.objects["deployment", services[1]] = {"spec": spec}
        self.objects["persistentvolumeclaim", "catalog"] = {}
        count = len(self.helm) - 1
        self.helm = ["superseded"] * count + ["deployed"]
        self.before()

    def download(self, folder, revision, _manifest):
        assert revision == REVISION
        # Each copy has a folder with a name like this one, from `mkdtemp`.
        cache = folder / "catalog/tmp9te8j_z"
        path = cache / "bundles" / self.record["bundle_id"]
        record = {**self.record, "bundle_path": str(path)}
        inputs.write(folder / catalog.RECORD, json.dumps(record))
        return record

    def build(self, folder, record, peers, embedding, _searched=None):
        assert peers == ["172.20.0.2", "172.20.0.2"]
        model = embedding["services"]["ollama-embedding"]
        assert model == {"image": "ollama", "environment": {"A": "1"}}
        work = folder / "build" / record["bundle_id"]
        work.mkdir(exist_ok=True)
        binding = {"index": f"index-{record['bundle_id'][0]}"}
        (work / BINDING_NAME).write_text(json.dumps(binding))
        (work / SECRET_NAME).write_text(record["bundle_id"])

    def of_kind(self, kind):
        return {name for of, name in self.objects if of == kind}


@pytest.fixture
def folder(tmp_path):
    folder = tmp_path / "site"
    folder.mkdir(mode=0o700)
    return folder


@pytest.fixture
def file(tmp_path, folder):
    """The example settings, with a folder of this test"""
    text = EXAMPLE.read_text().replace("/srv/depositarai", str(folder))
    file = tmp_path / "my-site.yaml"
    file.write_text(text)
    return file


@pytest.fixture
def machine(file):
    machine = Machine()
    site = compact_json(yaml.safe_load(file.read_text())["site"]).decode()
    # Some systems let the group change every new file.
    before = os.umask(0o002)
    with (
        patch.dict(os.environ, DEPOSITAR_SITE=site, KUBECONFIG="fixture"),
        patch.object(subprocess, "run", side_effect=machine.run),
        patch.object(inputs, "import_embedding"),
        patch.object(run, "require_clean_revision", return_value=REVISION),
        patch.object(
            catalog, "download", side_effect=machine.download
        ) as copied,
        patch.object(catalog, "build", side_effect=machine.build) as fill,
    ):
        machine.copy, machine.fill = copied, fill
        yield machine
    os.umask(before)


def invoke(file):
    """Return the status, the output and the errors of the command."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            status = cli.main(["install", str(file)]) or 0
        except SystemExit as stopped:
            status = stopped.code
    return status, out.getvalue(), err.getvalue()


def installed(file):
    status, out, err = invoke(file)
    assert (status, err) == (0, ""), err
    return out


def refused(file, machine):
    """Return why the command stopped before it changed the cluster."""
    status, _, err = invoke(file)
    assert status == 1 and not machine.releases and not machine.changes
    return err


def render(tmp_path, made, file):
    """Render what a release with these values installs."""
    names = []
    for name, values in (("made", made), ("release", RELEASE)):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(values))
        names += ["-f", str(path)]
    options = ["--namespace", "depositarai", *names[:2], "-f", str(file)]
    options += [*names[2:], "--kube-version", KUBERNETES_VERSION]
    result = subprocess.run(
        ["helm", "template", "depositarai", str(CHART), *options],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def pods(text):
    return {
        row["metadata"]["name"]: row["spec"]["template"]["spec"]
        for row in yaml.safe_load_all(text)
        if row["kind"] in {"Deployment", "StatefulSet", "Job"}
    }


def test_it_builds_the_index_before_the_site(machine, folder, file, tmp_path):
    out = installed(file)
    (scope, first, _), (_, second, last) = machine.releases
    assert scope == ["depositarai", "depositarai", ""]
    # The settings of the person come last, so they win.
    assert last == str(file)
    assert first["onlyIndex"] and "onlyIndex" not in second
    assert set(pods(render(tmp_path, first, file))) == {
        "opensearch-search",
        "filtered-embedding",
    }
    site = render(tmp_path, second, file)
    assert set(pods(site)) == {
        "conversation-api",
        "filtered-embedding",
        "opensearch-search",
        "resource-extractor",
        "session-redis",
        "web",
        "web-nginx",
    }
    # It mounts the catalog that belongs to the index.
    assert f"subPath: tmp9te8j_z/bundles/{RECORD['bundle_id']}" in site
    assert "port-forward --address=127.0.0.1" in out


@pytest.mark.parametrize("step", ["Turn on the entry", "Let visitors in"])
def test_visitors_need_only_the_settings_of_their_page(
    machine, file, tmp_path, step
):
    visitors = {}
    for heading in ("Turn on the entry", step):
        text = commands_under("open-to-visitors.md", heading, "yaml")
        visitors |= yaml.safe_load(text)
    office = visitors["cutover"]["office"]
    office |= {"clientFingerprints": ["a" * 64], "tls": "office-tls"}
    visitors["images"]["office-origin"] = RELEASE["images"]["office-origin"]
    values = yaml.safe_load(file.read_text()) | visitors
    file.write_text(yaml.safe_dump(values))
    installed(file)
    # The release writes these two for the check and for visitors.
    _, made, _ = machine.releases[-1]
    made["inputs"]["entrySettings"] = office["settings"] = "settings"
    file.write_text(yaml.safe_dump(values))
    text = render(tmp_path, made, file)
    assert {"public-edge", "quota-redis", "office-origin"} <= set(pods(text))
    [web] = pods(text)["web"]["containers"]
    origin = "https://search.example.org"
    assert {"name": "WEB_NATIVE_PUBLIC_ORIGIN", "value": origin} in web["env"]
    # Until visitors may come in, no port of the machine is open.
    assert ("hostPort" in text) == (step == "Let visitors in")


def test_the_chart_takes_what_the_command_makes(
    machine, folder, file, tmp_path
):
    installed(file)
    case = unittest.TestCase()
    for _, made, _ in machine.releases:
        text = render(tmp_path, made, file)
        result = validate(text)
        assert result.returncode == 0, result.stdout
        for pod in pods(text).values():
            assert_restricted(case, pod)
        assert not [word for word in OUTSIDE if word in text.lower()]
        # Every object that a Pod reads is there.
        known = machine.of_kind("configmap") | {"gateway", "sessions"}
        known |= {
            row["metadata"]["name"]
            for row in yaml.safe_load_all(text)
            if row["kind"] == "ConfigMap"
        }
        for volume in itertools.chain.from_iterable(
            pod.get("volumes", []) for pod in pods(text).values()
        ):
            if "secret" in volume:
                name = volume["secret"]["secretName"]
                assert name in machine.of_kind("secret")
            if not volume.get("configMap", {"optional": True}).get("optional"):
                assert volume["configMap"]["name"] in known


def test_each_volume_is_a_folder_that_stays(machine, folder, file, tmp_path):
    installed(file)
    made = machine.releases[-1][1]
    rows = [*yaml.safe_load_all(render(tmp_path, made, file))]
    volumes = [row for row in rows if row["kind"] == "PersistentVolume"]
    # Only the public entry counts the searches of each visitor.
    assert len(volumes) == len(inputs.VOLUMES) - 1
    for row in volumes:
        path = Path(row["spec"]["local"]["path"])
        assert path.parent == folder and path.is_dir()
        assert row["spec"]["persistentVolumeReclaimPolicy"] == "Retain"
        notes = row["metadata"]["annotations"]
        assert notes["helm.sh/resource-policy"] == "keep"


def test_every_password_is_new_and_nobody_else_can_read_it(
    machine, folder, file
):
    out = installed(file)
    private = folder / "private"
    passwords = {read_secret(private / name) for name in inputs.PASSWORDS}
    assert len(passwords) == len(inputs.PASSWORDS)
    shown = out + str(machine.programs)
    assert not [value for value in passwords if value in shown]
    for path in folder.rglob("*"):
        # Only the words of the search are public.
        if folder / "dictionary" not in (path, *path.parents):
            assert not path.stat().st_mode & 0o077, path


def test_the_cluster_gets_the_files_of_the_folder(machine, folder, file):
    installed(file)
    names = machine.releases[-1][1]["inputs"]
    for key, files in inputs.SECRETS.items():
        data = machine.objects["secret", names[key]]["data"]
        assert data == {
            Path(name).name: base64.b64encode(
                (folder / "private" / name).read_bytes()
            ).decode()
            for name in files
        }
    row = machine.objects["secret", names["queryCredentials"]]
    value = base64.b64decode(row["data"]["index_query_password"])
    assert value.decode() == RECORD["bundle_id"]


def test_a_second_run_makes_nothing_again(machine, folder, file):
    installed(file)
    before = dict(machine.objects)
    made = machine.releases[-1][1]
    files = {
        path: path.read_bytes()
        for path in (folder / "private").rglob("*")
        if path.is_file() and path.name != "objects.json"
    }
    # Somebody withdrew a dataset in the meantime.
    for name in inputs.LISTS.values():
        before["configmap", name] = {"data": {"changed": "later"}}
    machine.objects = dict(before)
    machine.programs.clear()
    installed(file)
    assert machine.objects == before
    assert machine.releases[-1][1] == made and len(machine.releases) == 3
    assert all(path.read_bytes() == files[path] for path in files)
    assert not [
        words for words in machine.programs if "install-common" in words
    ]


def test_it_goes_on_after_a_failed_build(machine, folder, file):
    machine.fill.side_effect = KeyboardInterrupt
    status, _, err = invoke(file)
    assert (status, err) == (130, "\nThe same command goes on from here.\n")
    machine.fill.side_effect = machine.build
    installed(file)
    only_index = [made.get("onlyIndex") for _, made, _ in machine.releases]
    assert only_index == [True, True, None]


def test_certificates_are_renewed_before_they_end(machine, folder, file):
    installed(file)
    node = folder / "private/index/node.pem"
    authority = folder / "private/index-ca/root-ca.pem"
    first, root = node.read_bytes(), authority.read_bytes()
    names = machine.releases[-1][1]["inputs"]
    left = expiry(first) - datetime.now(timezone.utc)
    assert timedelta(days=360) < left < timedelta(days=370)
    with patch.object(inputs, "RENEW", timedelta(days=400)):
        installed(file)
    assert node.read_bytes() != first and authority.read_bytes() == root
    assert (
        machine.releases[-1][1]["inputs"]["catalogTLS"] != names["catalogTLS"]
    )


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


def test_it_never_takes_the_site_of_another_folder(machine, folder, file):
    other = space(**{run.LABEL: "another"})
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
        machine.objects[name] = space(**{run.LABEL: "another"})
        machine.owners[run.LABEL] = "another"

    machine.race = race
    status, _, _ = invoke(file)
    assert status == 1 and not machine.releases
    assert machine.objects[name]["metadata"]["labels"][run.LABEL] == "another"
    assert not machine.changes


def test_one_folder_serves_one_site(machine, folder, file):
    installed(file)
    files = {path: path.stat().st_mtime_ns for path in folder.rglob("*")}
    machine.releases.clear()
    machine.changes.clear()
    machine.objects["namespace", "depositarai-shadow"] = space()
    reason = f"{folder} must be empty, or made for this namespace"
    with (
        patch.object(run, "NAMESPACE", "depositarai-shadow"),
        patch.object(run, "SCOPE", ("--namespace", "depositarai-shadow")),
    ):
        assert reason in refused(file, machine)
    machine.objects["namespace", "kube-system"]["metadata"]["uid"] = "other"
    assert reason in refused(file, machine)
    assert files == {
        path: path.stat().st_mtime_ns for path in folder.rglob("*")
    }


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
    (folder / "mark").write_text("new")
    (folder / "mark").chmod(0o600)
    installed(file)
    assert ("secret", "password-of-the-old-site") in machine.objects


def test_models_of_the_operator_stay(machine, folder, file):
    """The operator brought all models, and links between them."""
    models = folder / "models"
    (models / "embedding").mkdir(mode=0o700, parents=True)
    models.chmod(0o700)
    for name in ("embedding.gguf", "embedding/weights", "answer.gguf"):
        (models / name).write_text("theirs")
    (models / "embedding/link").symlink_to("weights")
    before = tree(models)
    installed(file)
    assert tree(models) == before


def test_a_lost_folder_is_not_made_again(machine, folder, file):
    installed(file)
    shutil.rmtree(folder)
    folder.mkdir(mode=0o700)
    machine.releases.clear()
    machine.changes.clear()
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
    machine.releases.clear()
    machine.changes.clear()
    assert "must be empty" in refused(file, machine)


@pytest.mark.parametrize("name", ["dictionary", "private", "dictionary/en"])
def test_a_link_in_the_folder_is_refused(
    machine, folder, file, tmp_path, name
):
    installed(file)
    machine.releases.clear()
    machine.changes.clear()
    theirs = tmp_path / "theirs"
    theirs.mkdir(mode=0o700)
    shutil.rmtree(folder / name)
    (folder / name).symlink_to(theirs)
    assert f"{folder / name} is a link" in refused(file, machine)
    assert not list(theirs.iterdir())


@pytest.mark.parametrize("text", ["password\n", "", "g" * 64])
def test_a_weak_password_stops_first(machine, folder, file, text):
    installed(file)
    machine.releases.clear()
    machine.changes.clear()
    (folder / "private/api_key").write_text(text)
    assert "api_key" in refused(file, machine)


def test_a_password_for_everybody_stops_first(machine, folder, file):
    installed(file)
    machine.releases.clear()
    machine.changes.clear()
    (folder / "private/redis-password").chmod(0o644)
    assert "redis-password" in refused(file, machine)


def test_the_old_site_stays_whole_until_the_new_one_runs(
    machine, folder, file
):
    installed(file)
    before = {
        key: row for key, row in machine.objects.items() if key[0] != "service"
    }
    machine.record = {**RECORD, "bundle_id": "9" * 64}
    machine.fails = True
    assert invoke(file)[0] == 1
    assert before.items() <= machine.objects.items()
    machine.fails = False
    installed(file)
    names = machine.releases[-1][1]["inputs"]
    old = [name for kind, name in before if name.startswith("query")]
    assert not {names["queryBinding"], names["queryCredentials"]} & {*old}


def test_it_knows_the_catalog_that_the_site_searches(machine, file):
    installed(file)
    assert machine.fill.call_args.args[-1] is None
    machine.record = {**RECORD, "bundle_id": "9" * 64}
    installed(file)
    assert machine.fill.call_args.args[-1] == RECORD["bundle_id"]


def tree(root):
    """Return the content of each file, and the name of each folder."""
    return {
        path.relative_to(root): path.is_file() and path.read_bytes()
        for path in root.rglob("*")
    }


@pytest.mark.parametrize("rebuild", [False, True])
def test_it_goes_on_from_every_step(machine, folder, file, tmp_path, rebuild):
    """A run can end before each step: what is there then is enough."""
    states = []
    if rebuild:
        machine.objects["secret", "password-of-the-old-site"] = {}
        inputs.write(folder / "mark", "new")

    def keep():
        copied = tmp_path / f"copy-{len(states)}"
        shutil.copytree(folder, copied)
        states.append((copied, copy.deepcopy((machine.objects, machine.helm))))

    # Each program and each file or folder that gets its place is a step.
    machine.before = keep
    rename, make = Path.rename, Path.mkdir

    def step(real):
        def wrapped(path, *args, **options):
            if folder in path.parents:
                keep()
            return real(path, *args, **options)

        return wrapped

    with (
        patch.object(Path, "rename", step(rename)),
        patch.object(Path, "mkdir", step(make)),
        patch.object(inputs, "write", side_effect=step(inputs.write)),
    ):
        installed(file)
    machine.before = lambda: None

    def kinds():
        return {(kind, name.split("-")[0]) for kind, name in machine.objects}

    expected, files, pending = kinds(), {*tree(folder)}, set()
    for copied, (objects, helm) in states:
        shutil.rmtree(folder)
        shutil.copytree(copied, folder)
        machine.objects, machine.helm = objects, helm
        pending.update(helm)
        installed(file)
        assert kinds() == expected and machine.helm[-1] == "deployed"
        assert {*tree(folder)} == files
    assert {"pending-install", "pending-upgrade"} <= pending


def test_the_cluster_must_be_this_machine(machine, file):
    [node] = machine.nodes
    machine.nodes = [node, node]
    assert "must be this one machine" in refused(file, machine)
    machine.nodes = [{"metadata": {}, "status": {"nodeInfo": {}}}]
    machine.nodes[0]["status"]["nodeInfo"]["machineID"] = "another"
    assert "must be this one machine" in refused(file, machine)


def test_a_missing_key_stops_before_anything_is_made(machine, folder, file):
    machine.objects["secret", "model-key"]["data"].clear()
    status, _, err = invoke(file)
    assert status == 1 and "the Secret model-key has no key" in err
    assert not (folder / "private/api_key").exists()


def test_wrong_settings_stop_first(machine, folder, file):
    file.write_text(file.read_text().replace("monitoring:", "monitorring:"))
    assert "monitorring" in refused(file, machine)
    assert not list(folder.iterdir())


def test_settings_without_a_folder_are_refused(machine, file):
    text = file.read_text().replace("  folder:", "  index:")
    file.write_text(text)
    assert machine.releases == []
    status, _, err = invoke(file)
    assert status == 1 and "storage" in err


def test_two_runs_never_work_in_one_folder(machine, folder, file):
    with private_io.locked_directory(folder):
        assert "Another install works" in refused(file, machine)


def test_it_never_runs_as_root(machine, file):
    with patch.object(os, "getuid", return_value=0):
        assert "not as root" in refused(file, machine)


def test_another_site_starts_the_program_again(machine, file):
    """The modules read the site when they load."""
    with (
        patch.dict(os.environ, DEPOSITAR_SITE=""),
        patch.object(os, "execv", side_effect=SystemExit(0)) as again,
    ):
        assert invoke(file)[0] == 0
        site = json.loads(os.environ["DEPOSITAR_SITE"])
    assert site == yaml.safe_load(file.read_text())["site"]
    [(program, words)] = [call.args for call in again.call_args_list]
    assert (program, words) == (sys.executable, [program, *sys.orig_argv[1:]])
    assert not machine.releases


def test_a_nightly_refresh_owns_the_catalog(machine, folder, file):
    installed(file)
    root = str(folder / "refresh")
    file.write_text(f"{file.read_text()}\nrefresh: {{root: {root}}}\n")
    machine.copy.reset_mock()
    installed(file)
    assert machine.releases[-1][0][2] == root
    machine.copy.assert_not_called()


def test_it_never_moves_the_visitors_of_a_refreshed_site(machine, file):
    """The settings lost `refresh.root`, and the last release broke off."""
    installed(file)
    service = machine.objects["service", "conversation-api"]
    service["spec"]["selector"][SLOT] = "0123456789abcdef"
    machine.helm.append("pending-upgrade")
    machine.releases.clear()
    machine.changes.clear()
    status, _, err = invoke(file)
    assert status == 1 and not machine.releases
    assert "rollback" not in machine.changes
    assert "refresh.root" in err


def test_a_refresh_needs_an_installed_site(machine, folder, file):
    file.write_text(f"{file.read_text()}\nrefresh: {{root: /example}}\n")
    status, _, err = invoke(file)
    assert status == 1 and not machine.releases
    assert "install the site once without refresh.root" in err
