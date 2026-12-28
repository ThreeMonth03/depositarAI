"""Run the command on a stand-in for the cluster and all downloads.

Helm is real: it merges the settings, and renders what a release would install.
"""

import base64
import copy
import functools
import io
import itertools
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest
import yaml

from depositarai import eligibility, model_policy, private_io
from depositarai.api import check_model_service
from depositarai.api.shared.model_service import ModelService
from depositarai.operations import cli
from depositarai.operations.catalog.access import BINDING_NAME, SECRET_NAME
from depositarai.operations.catalog.build_index import COMPLETION
from depositarai.operations.deployment import certificate_check, tls
from depositarai.operations.deployment.install import (
    catalog,
    inputs,
    network,
    nightly,
    run,
)
from depositarai.operations.deployment.refresh import cluster, visibility
from depositarai.operations.deployment.refresh import run as refresh
from depositarai.operations.deployment.refresh.record import SLOT, STATE
from depositarai.operations.deployment.release import commands, settings, units
from depositarai.operations.deployment.release import run as release
from depositarai.operations.deployment.release.retired_settings import RENAMES
from depositarai.operations.metadata_sync import cache
from depositarai.operations.models import preparation
from depositarai.operations.shared import kubernetes_yaml, openssl
from depositarai.secrets import read_secret
from depositarai.serialization import compact_json
from depositarai.transport.http import HTTPResponse
from tests.api.shared.test_model_service import completion, refusal
from tests.deployment.k3s.chart import (
    CHART,
    DEPLOY,
    FIXTURE,
    KUBERNETES_VERSION,
    assert_restricted,
    validate,
)
from tests.deployment.k3s.test_settings import _png
from tests.support.handbook import commands_under

EXAMPLE = DEPLOY / "k3s/my-site/site.yaml"
[REFRESH] = re.findall("^refresh: .*", EXAMPLE.read_text(), re.M)
OFF = "refresh: {enabled: false}"
REVISION = "c" * 40
RECORD = {
    "bundle_id": "1" * 64,
    "manifest": "2" * 64,
    "documents": 2,
    "chunks": 3,
}
DIGEST = "sha256:" + "4" * 64
IMAGE = "ollama@" + DIGEST
FILES = "files: {per_night: 0}"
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
        self.saved = {}  # values of earlier revisions
        self.syncs_slot = False  # a release goes on with this by itself
        self.values = {}
        self.settings = "{}"  # the file of the installed release
        self.asked = []  # the address of each model service that was asked
        self.questions = []
        self.reply = completion(
            '{"reply":{"kind":"new_search","topic":"rain","roles":{}}}'
        )
        self.probe_objects = {}
        self.probe_history = []
        self.releases = []
        self.checks = []
        self.changes = []
        self.programs = []
        self.record = RECORD
        self.fails = False
        self.unpublished = False  # main has no images of this commit yet
        self.no_manager = False  # systemd doesn't run for this user
        self.image = IMAGE  # of the model for the vectors in this version
        self.timers = False  # whether those of the refresh are on
        self.hourly_only = False
        self.refused = None  # the object that Kubernetes doesn't take
        self.days = 0  # so far in the future is the command
        self.real = subprocess.run
        self.before = lambda: None
        self.race = lambda: None

    def run(self, words, **options):
        words = [str(word) for word in words]
        # A look at a certificate changes nothing.
        if words[:3] != ["openssl", "x509", "-noout"]:
            self.before()
        self.programs.append(words)
        if words[0] == "openssl" and "-days" in words:
            place = words.index("-days") + 1
            words[place] = str(int(words[place]) + self.days)
        # Run the read-only preview, but stand in for guarded commands.
        if (
            len(words) > 3
            and Path(words[3]).name == "image-filesystem.py"
            and words[4] == "guard"
        ):
            words = words[6:]
        if nightly.RELEASE in words:
            words = ["refresh_units", *words]
        elif {"openssl", "kubeconform", "template", sys.executable} & {*words}:
            return self.real(words, **options)
        if words[0] == "bash":
            words = words[1:]
        name = Path(words[0]).stem.replace("-", "_")
        answer = getattr(self, f"{name}_")(words, options)
        status = answer if isinstance(answer, int) else 0
        return subprocess.CompletedProcess(words, status, answer)

    def send(self, request, **_limits):
        """Answer the question to a model service."""
        self.asked.append(request.url)
        self.questions.append(request)
        reply = self.reply
        if "colour" in str(json.loads(request.body)["response_format"]):
            reply = completion('{"colour":"green"}')
        return HTTPResponse(reply.status, (), reply.body, request.url)

    def htpasswd_(self, words, options):
        assert words[1:] == ["-niBC", "12", "admin"]
        assert len(options["input"]) == 64
        return f"admin:$2y$12${'h' * 53}\n\n"

    def refresh_units_(self, words, options):
        """Check the settings and the image, and start the first timer."""
        assert words[4:6] == [nightly.RELEASE, "--refresh-units"]
        file = Path(words[-1])
        settings = json.loads(file.read_text())
        units.require_absolute_paths(settings)
        assert settings["environment"].items() <= options["env"].items()
        # Without this record, a timer would run that nobody turns off.
        assert (file.parent / STATE).exists()
        if self.no_manager or self.image.partition("@")[2] != (
            (file.parent / units.COMPARED).read_text()
        ):
            return 1
        rendered = units.render_units(inputs.ROOT, Path(words[-2]), file)
        directory = units.user_unit_directory()
        directory.mkdir(parents=True, exist_ok=True)
        (directory / units.SERVICE).write_bytes(rendered[units.SERVICE])
        self.timers = True
        self.before()
        return 0

    def systemctl_(self, words, _options):
        if words[3] == "show":
            hourly = words[-1] == units._timer(units.VISIBILITY)
            on = self.timers or (self.hourly_only and hourly)
            state = "enabled" if on else "disabled"
            active = "active" if on else "inactive"
            return f"UnitFileState={state}\nActiveState={active}\n".encode()
        assert words[-2:] == [units.TIMER, units._timer(units.VISIBILITY)]
        self.hourly_only = False
        self.timers = words[3] == "enable"
        return b""

    def install_common_(self, words, _options):
        Path(words[-1]).write_text("weights")

    def all_values(self):
        """Merge the defaults, the settings and the made values, as Helm."""
        with TemporaryDirectory() as folder:
            site, made = Path(folder, "site.yaml"), Path(folder, "made.json")
            site.write_text(self.settings)
            made.write_text(json.dumps(self.values))
            flags = ("-f", str(site), "-f", str(made))
            return settings.merged_values("site", flags, CHART / "values.yaml")

    def helm_(self, words, _options):
        """Keep the revisions of one release, as Helm does it."""
        action, *rest = words[3:]
        if action == "get":
            assert rest[:2] == ["values", "depositarai"]
            if "--revision" in rest:
                number = int(rest[rest.index("--revision") + 1])
                return json.dumps(self.saved.get(number, self.values)).encode()
            if "--all" not in rest:
                return json.dumps(self.values).encode()
            return json.dumps(self.all_values()).encode()
        rows = [
            {"name": "depositarai", "revision": number, "status": status}
            for number, status in enumerate(self.helm, 1)
        ]
        if action == "list":
            assert "--all" not in rest
            assert {"--failed", "--pending", "--deployed"} <= set(rest)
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
            number = int(rest[1])
            assert action == "rollback"
            assert self.helm[number - 1] in {"deployed", "superseded"}
            self.values = self.saved.get(number, self.values)
            self.helm = ["superseded"] * len(self.helm) + ["deployed"]
        return b""

    def kubectl_(self, words, _options):
        assert words[1] == "--namespace"
        action, *rest = words[3:]
        if action == "get" and rest[0] == "pods":
            return self.live_pods()
        if (
            action == "get"
            and rest[:2] == ["service", "conversation-api"]
            and "--ignore-not-found" not in rest
        ):
            return compact_json(self.objects["service", "conversation-api"])
        if action in ("create", "delete", "wait") or "-i" in rest:
            return self.network(action, rest, _options)
        return getattr(self, action.replace("-", "_"))(rest)

    def live_pods(self):
        config = yaml.safe_load(self.settings)["models"]
        enabled = config.get("reranker", {}).get("enabled", True)
        env = {
            "SOURCE_REVISION": REVISION,
            "SEARCH_API_MANIFEST_SHA256": RECORD["manifest"],
            "SEARCH_API_RERANK_ENABLED": str(int(enabled)),
        }
        if not config.get("answer", True):
            env["SEARCH_API_LITERAL_SEARCH"] = "1"
            env["SEARCH_API_RERANK_ENABLED"] = "0"
        pods = []
        for name in (
            "conversation-api",
            "web",
            "web-nginx",
            "opensearch-search",
            "filtered-embedding",
            "reranker",
        ):
            labels = {
                "app.kubernetes.io/name": "site",
                "app.kubernetes.io/component": name,
                SLOT: self.values["refresh"]["slot"],
            }
            container = {
                "name": name,
                "env": [
                    {"name": key, "value": value} for key, value in env.items()
                ],
            }
            pods.append(
                {
                    "metadata": {"labels": labels},
                    "spec": {"containers": [container]},
                    "status": {
                        "conditions": [{"type": "Ready", "status": "True"}]
                    },
                }
            )
        return compact_json({"items": pods})

    def network(self, action, rest, options):
        if action == "wait":
            assert rest[1].removeprefix("pod/") in self.probe_objects
            return b""
        if action == "delete":
            return self.delete_probe(*rest)
        data = json.loads(options["input"])
        if action == "exec":
            assert rest[0] == "-i" and rest[1] in self.probe_objects
            program = "python", "-m", check_model_service.__name__
            assert tuple(rest[2:]) == ("--", *program)
            role, settings = data
            service = ModelService(**settings)
            return compact_json(check_model_service.fault(role, service, self))
        name = data["metadata"]["name"]
        if action == "create":
            assert name not in self.probe_objects
            self.probe_objects[name] = data
            self.probe_history.append(data)
        return b""

    def delete_probe(self, kind, name, flag):
        assert flag == "--ignore-not-found"
        if kind == "pod,networkpolicy":
            key, value = name.removeprefix("--selector=").split("=")
            for old, obj in list(self.probe_objects.items()):
                if obj["metadata"]["labels"].get(key) == value:
                    del self.probe_objects[old]
        elif obj := self.probe_objects.pop(name, None):
            assert kind == obj["kind"].lower()
        return b""

    def api_resources(self, _words):
        return b"configmaps\nevents\npersistentvolumeclaims\npods\nsecrets\n"

    def patch(self, words):
        kind, name, merge, flag, data = words
        assert (merge, flag) == ("--type=merge", "--patch")
        self.objects[kind, name].update(json.loads(data))
        return b""

    def apply(self, words):
        owner = words[1].partition("=")[2]
        assert words[0] == "--server-side"
        for row in json.loads(Path(words[-1]).read_text())["items"]:
            key = row["kind"].lower(), row["metadata"]["name"]
            if self.refused and key[1].startswith(self.refused):
                # Kubernetes repeats the whole patch in some of its answers.
                patch = json.dumps(row)
                answer = f'The request is invalid: patch: "{patch}"'.encode()
                raise subprocess.CalledProcessError(1, words, stderr=answer)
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
        if output == "jsonpath={.items[*].spec.podCIDRs[*]}":
            networks = [b"198.51.100.0/24", b"203.0.113.0/24"]
            if len(self.releases) > 2:
                networks.reverse()
            return b" ".join(networks)
        if output == "jsonpath={.spec.clusterIP}":
            assert what == ["service", "kube-dns"]
            return b"192.0.2.1"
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
        if output == "jsonpath={.metadata.uid}":
            return b"service-1"
        if output.startswith("jsonpath={.data."):
            key = output[16:-1].replace(r"\.", ".")
            return row["data"].get(key, "").encode()
        return json.dumps(row).encode()

    def k3s_release_(self, words, options):
        only_check = "--pull-only" in words
        if only_check:
            words.remove("--pull-only")
        assert words[1] == "--only-given"
        # The folder stays locked as long as this program runs.
        [lock] = options["pass_fds"]
        assert options["env"]["SITE_FOLDER_LOCK_FD"] == str(lock)
        made = json.loads(Path(words[6]).read_text())
        if self.fails or self.unpublished:
            return 1
        if only_check:
            self.checks.append(made)
            return 0
        root = words[4]
        assert (Path(words[6]).parent / STATE).exists() == bool(root)
        # Helm refuses another release while one is pending.
        assert self.syncs_slot or self.helm[-1:] in ([], ["deployed"])
        status = "pending-upgrade" if self.helm else "pending-install"
        self.helm.append(status)
        self.before()
        self.releases.append((words[2:5], made, words[-1]))
        self.values, self.settings = made, Path(words[-1]).read_text()
        services = ["opensearch-search", "filtered-embedding"]
        if not made.get("onlyIndex"):
            services.append("conversation-api")
        for name in services:
            spec = {
                "clusterIP": "172.20.0.2",
                "selector": {SLOT: made["refresh"]["slot"]},
            }
            if name == "conversation-api":
                spec["selector"].update(
                    {
                        "app.kubernetes.io/name": "site",
                        "app.kubernetes.io/component": name,
                    }
                )
            self.objects["service", name] = {
                "metadata": {"uid": "service-1"},
                "spec": spec,
            }
        env = [{"name": "A", "value": "1"}]
        container = {"image": self.image, "env": env}
        spec = {"template": {"spec": {"containers": [container]}}}
        self.objects["deployment", services[1]] = {"spec": spec}
        self.objects["persistentvolumeclaim", "catalog"] = {}
        count = len(self.helm) - 1
        self.helm = ["superseded"] * count + ["deployed"]
        self.before()
        return 0

    def download(self, folder, revision, _manifest):
        assert revision == REVISION
        # Each copy has a folder with a name like this one, from `mkdtemp`.
        cache = folder / "catalog/tmp9te8j_z"
        path = cache / "bundles" / self.record["bundle_id"]
        record = {**self.record, "bundle_path": str(path)}
        inputs.write(folder / catalog.RECORD, json.dumps(record))
        return record

    def build(
        self, folder, record, peers, embedding, _installed_bundle_id=None
    ):
        assert peers == ("172.20.0.2", "172.20.0.2")
        # The model of the version before still runs at this moment.
        model = embedding["services"]["ollama-embedding"]
        assert model == {"image": IMAGE, "environment": {"A": "1"}}
        work = folder / "build" / record["bundle_id"]
        work.mkdir(exist_ok=True)
        # The vectors stay, also if a later version has another image.
        if not (work / catalog.SERVICE).exists():
            service = json.dumps({"embedding": embedding})
            inputs.write(work / catalog.SERVICE, service)
        binding = {"index": f"index-{record['bundle_id'][0]}"}
        (work / BINDING_NAME).write_text(json.dumps(binding))
        (work / SECRET_NAME).write_text(record["bundle_id"])
        inputs.write(work / COMPLETION, json.dumps({"vectors_sha256": "3"}))

    def of_kind(self, kind):
        return {name for of, name in self.objects if of == kind}


@pytest.fixture
def folder(tmp_path):
    folder = tmp_path / "site"
    folder.mkdir(mode=0o700)
    return folder


@pytest.fixture
def file(tmp_path, folder):
    """The example settings, with a folder of this test and no refresh"""
    text = EXAMPLE.read_text().replace("/srv/depositarai", str(folder))
    text = text.replace(REFRESH, OFF)
    file = tmp_path / "my-site/site.yaml"
    file.parent.mkdir()
    file.write_text(text)
    return file


@pytest.fixture
def machine(file, tmp_path):
    machine = Machine()
    result = tmp_path / "result/last-run.json"
    result.parent.mkdir()
    lingers = tmp_path / pwd.getpwuid(os.getuid()).pw_name
    lingers.touch()
    site = yaml.safe_load(file.read_text())["site"]
    site = compact_json(site).decode()
    # Some systems let the group change every new file.
    before = os.umask(0o002)
    with (
        patch.dict(
            os.environ,
            DEPOSITAR_SITE=site,
            KUBECONFIG="fixture",
            XDG_CONFIG_HOME=str(tmp_path / "config"),
        ),
        patch.object(subprocess, "run", side_effect=machine.run),
        patch.object(commands, "_probe", return_value=""),
        patch.object(inputs, "import_embedding"),
        patch.object(
            shutil,
            "disk_usage",
            return_value=unittest.mock.Mock(free=60_000_000_000),
        ),
        patch.object(
            network,
            "_image",
            return_value=RELEASE["images"]["conversation-api"],
        ),
        patch.object(nightly, "LINGER", tmp_path),
        patch.object(nightly.status, "STATUS_FILE", result),
        patch.object(run, "require_clean_revision", return_value=REVISION),
        patch.object(
            catalog, "download", side_effect=machine.download
        ) as copied,
        patch.object(
            run.refresh_binding, "require_embedding"
        ) as check_embedding,
        patch.object(catalog, "build", side_effect=machine.build) as fill,
    ):
        machine.copy, machine.fill = copied, fill
        machine.check_embedding = check_embedding
        yield machine
    os.umask(before)


@pytest.fixture
def refresh_config(file):
    """The example settings as they are, so with the nightly refresh"""
    file.write_text(file.read_text().replace(OFF, REFRESH))
    return file


def invoke(file, *flags):
    """Return the status, the output and the errors of the command."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            status = cli.main(["install", *flags, str(file)]) or 0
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


def refused_probe(file, machine):
    status, _, err = invoke(file)
    assert status == 1 and not machine.releases
    assert machine.changes == [("namespace", run.NAMESPACE)]
    return err


def render(tmp_path, made, file, namespace="depositarai"):
    """Render what a release with these values installs."""
    names = []
    for name, values in (("made", made), ("release", RELEASE)):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(values))
        names += ["-f", str(path)]
    options = ["--namespace", namespace, *names[:2], "-f", str(file)]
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
        for row in kubernetes_yaml.objects(text)
        if row["kind"] in {"Deployment", "StatefulSet", "Job"}
    }


def test_the_guides_choose_the_latest_release(tmp_path):
    source = tmp_path / "source"
    env = {**os.environ, "HOME": str(tmp_path), "GIT_ALLOW_PROTOCOL": "file"}

    def git(*args: str):
        return subprocess.check_output(
            ["git", *args], cwd=source, env=env, text=True
        ).strip()

    source.mkdir()
    git("init", "-q", "-b", "main")
    git("config", "user.name", "tests")
    git("config", "user.email", "tests@example.invalid")
    git("commit", "-q", "--allow-empty", "-m", "first")
    first = git("rev-parse", "HEAD")
    install = commands_under("install.md", "Get the code and the tools")
    update = commands_under("update-the-site.md", "Get a new version")

    def follow(commands: str, home: Path = tmp_path):
        env["HOME"] = str(home)
        lines = commands.split("bash scripts/operations/", 1)[0]
        lines = lines.rstrip().removesuffix("&&")
        lines = re.sub(r"https://[^ ]+\.git", str(source), lines)
        subprocess.run(["bash", "-eu", "-c", lines], env=env, check=True)
        return git("-C", str(home / "depositarAI"), "rev-parse", "HEAD")

    assert follow(install) == follow(update) == first
    git("tag", "v0.9.0")
    git("commit", "-q", "--allow-empty", "-m", "release")
    git("tag", "-a", "v0.10.0", "-m", "release")
    release = git("rev-parse", "HEAD")
    git("commit", "-q", "--allow-empty", "-m", "later")
    git("tag", "v0.11.0-rc.1")
    other = tmp_path / "other"
    other.mkdir()
    assert follow(update) == follow(install, other) == release


def test_install_keeps_the_previous_chart_label(machine, file):
    installed(file)
    machine.values["nameOverride"] = "depositarai-shadow"
    installed(file)
    assert machine.releases[-1][1]["nameOverride"] == "depositarai-shadow"


@pytest.mark.parametrize("label", ['""', "depositarai-shadow"])
def test_site_file_cannot_override_the_installed_selector(
    machine, file, label
):
    installed(file)
    machine.values["nameOverride"] = "depositarai-shadow"
    file.write_text(file.read_text() + f"\nnameOverride: {label}\n")
    machine.changes.clear()
    machine.releases.clear()
    assert "nameOverride: the commands set this" in refused(file, machine)


def test_reinstall_after_uninstall(machine, folder, file):
    installed(file)
    machine.helm.clear()
    machine.objects.pop(("service", "conversation-api"))
    shutil.disk_usage.return_value.free = 45_000_000_000
    installed(file)


def test_changed_source_refused_before_writes(
    machine, folder, refresh_config, monkeypatch
):
    installed(refresh_config)
    saved = folder / nightly.SETTINGS
    before = saved.read_bytes()
    original = json.loads(before)["environment"]["DEPOSITAR_SITE"]
    changed = json.loads(original)
    changed["filter"] = "organization:library"
    monkeypatch.setenv("DEPOSITAR_SITE", compact_json(changed).decode())
    refresh_config.write_text(
        refresh_config.read_text().replace(
            'filter: ""', 'filter: "organization:library"'
        )
    )
    count = len(machine.releases)
    code, _, error = invoke(refresh_config)
    assert code == 1 and "make-the-catalog-anew" in error
    assert saved.read_bytes() == before and len(machine.releases) == count


def test_install_rejects_an_old_record_even_on_the_same_slot(
    machine, folder, refresh_config
):
    installed(refresh_config)
    service = machine.objects["service", "conversation-api"]
    service["metadata"]["annotations"] = {
        "depositar.ai/catalog-switch": "newer"
    }
    before = (folder / STATE).read_bytes()
    as_new(machine)
    error = refused(refresh_config, machine)
    assert "k3s_refresh_journal_mismatch" in error
    assert (folder / STATE).read_bytes() == before


def test_update_checks_the_serving_catalog_before_preparing_the_site(
    machine, folder, refresh_config
):
    installed(refresh_config)
    active = json.loads((folder / STATE).read_text())["active"]
    machine.check_embedding.side_effect = ValueError(
        "catalog_embedding_mismatch"
    )
    with patch.object(run, "_prepare") as prepare:
        code, _, error = invoke(refresh_config)
    assert code == 1 and "catalog_embedding_mismatch" in error
    prepare.assert_not_called()
    machine.check_embedding.assert_called_once_with(active, run.MODEL_DIGEST)


def test_first_install_needs_room_before_claiming_the_folder(
    machine, folder, file
):
    shutil.disk_usage.return_value.free -= 1
    code, _, error = invoke(file)
    assert code == 1 and "1 byte" in error and "Make room" in error
    assert not list(folder.iterdir()) and not machine.releases
    shutil.disk_usage.return_value.free += 1
    installed(file)
    shutil.disk_usage.return_value.free = 0
    installed(file)


@pytest.mark.parametrize(
    ("picture", "rule"),
    [
        (None, "file"),
        (b"<svg/>", "PNG"),
        (b"\x89PNG\r\n\x1a\n", "PNG"),
        (b"\x89PNG\r\n\x1a\n" + bytes(16), "PNG"),
        (
            b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR"
            + (256).to_bytes(4)
            + (512).to_bytes(4),
            "square",
        ),
        (bytes(300001), "300"),
    ],
)
def test_a_bad_logo_stops_before_install(machine, file, picture, rule):
    file.write_text(file.read_text().replace("page:", "page:\n  logo: a.png"))
    if picture is not None:
        file.with_name("a.png").write_bytes(picture)
    error = refused(file, machine)
    assert "page.logo" in error and "a.png" in error and rule in error


@pytest.mark.parametrize("name", ["../logo.png", "/logo.png", "link/logo.png"])
def test_a_logo_cannot_leave_the_site(machine, file, name):
    file.with_name("link").symlink_to(file.parent.parent)
    file.write_text(
        file.read_text().replace("page:", f"page:\n  logo: {name}")
    )
    assert "page.logo" in refused(file, machine)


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


def visitor_settings(file, step):
    visitors = {}
    for heading in ("Turn on the entry", step):
        text = commands_under("open-to-visitors.md", heading, "yaml")
        visitors |= yaml.safe_load(text)
    listener_settings = visitors["entry"]["proxy"]
    listener_settings |= {
        "clientFingerprints": ["a" * 64],
        "tls": "office-tls",
    }
    visitors["images"]["frontMachineListener"] = RELEASE["images"][
        "frontMachineListener"
    ]
    return yaml.safe_load(file.read_text()) | visitors


@pytest.mark.parametrize(
    "step", ["Turn on the entry", "Let a few visitors in"]
)
def test_visitors_need_only_the_settings_of_their_page(
    machine, refresh_config, tmp_path, step
):
    file = refresh_config
    values = visitor_settings(file, step)
    listener_settings = values["entry"]["proxy"]
    file.write_text(yaml.safe_dump(values))
    status, out, err = invoke(file, "--check")
    assert (status, err) == (0, "")
    assert ("Visitors can open it" in out) == (step == "Let a few visitors in")
    assert ("port-forward" in out) == (step == "Turn on the entry")
    installed(file)
    # The release writes these two for the check and for visitors.
    _, made, _ = machine.releases[-1]
    made["inputs"]["entrySettings"] = listener_settings["settings"] = (
        "settings"
    )
    file.write_text(yaml.safe_dump(values))
    text = render(tmp_path, made, file)
    assert {"public-edge", "quota-redis", "office-origin"} <= set(pods(text))
    [web] = pods(text)["web"]["containers"]
    origin = "https://search.example.org"
    assert {"name": "WEB_PUBLIC_ORIGIN", "value": origin} in web["env"]
    # Until visitors may come in, no port of the machine is open.
    assert ("hostPort" in text) == (step == "Let a few visitors in")


@pytest.mark.parametrize("flags", [(), ("--check",)])
@pytest.mark.parametrize("refresh", [None, {"enabled": False}])
def test_public_install_requires_withdrawals(machine, file, flags, refresh):
    values = visitor_settings(file, "Let a few visitors in")
    values.pop("refresh")
    if refresh:
        values["refresh"] = refresh
    file.write_text(yaml.safe_dump(values))
    code, _, err = invoke(file, *flags)
    assert code == 1 and "refresh.enabled" in err
    assert "refresh.withdrawals" in err
    assert not machine.changes and not machine.releases

    values["refresh"] = {"enabled": False, "withdrawals": "manual"}
    file.write_text(yaml.safe_dump(values))
    code, out, err = invoke(file, *flags)
    assert (code, err) == (0, "")
    assert not machine.timers
    if flags:
        assert "by hand" in out


@pytest.mark.parametrize("policy", [None, {}, {"observability_access": False}])
def test_listener_uses_default_limits(machine, file, policy):
    values = visitor_settings(file, "Turn on the entry")
    if policy is None:
        del values["entryPolicy"]
    else:
        values["entryPolicy"] = policy
    file.write_text(yaml.safe_dump(values))
    code, out, err = invoke(file, "--check")
    assert (code, err) == (0, "")
    assert "20 / 3600 s, 60 / 3600 s, 300 / 3600 s" in out
    assert "10 / 3600 s, 40 / 3600 s, 1000 / 3600 s" in out
    installed(file)


def test_preview_says_why_a_limit_does_not_fit(machine, file):
    values = visitor_settings(file, "Turn on the entry")
    values["entryPolicy"] = {"quota_per_guest": 80}
    file.write_text(yaml.safe_dump(values))
    code, _, err = invoke(file, "--check")
    assert code == 1
    assert "quota_per_guest: 80 in 3600 s doesn't fit into" in err
    assert "quota_per_network, 60 in 3600 s" in err


def test_a_private_site_hears_that_its_limits_do_nothing(machine, file):
    values = yaml.safe_load(file.read_text())
    values["entryPolicy"] = {"quota_per_guest": 40}
    file.write_text(yaml.safe_dump(values))
    code, out, err = invoke(file, "--check")
    assert (code, err) == (0, "")
    assert "the limits in entryPolicy have no effect" in out


def test_preview_names_the_inaccessible_site_folder(
    machine, refresh_config, monkeypatch
):
    values = yaml.safe_load(refresh_config.read_text())
    values["models"] = {
        "answer": {"device": "0"},
        "scope": {"use": "answer"},
        "reranker": {"device": "1"},
    }
    del values["requests"]
    refresh_config.write_text(yaml.safe_dump(values))
    folder = Path(values["storage"]["folder"])
    original = Path.exists

    def exists(path, **options):
        if path == folder / "models/api":
            raise PermissionError(13, "Permission denied", str(path))
        return original(path, **options)

    monkeypatch.setattr(Path, "exists", exists)
    code, _, err = invoke(refresh_config, "--check")
    assert code == 1
    assert f"Cannot open the site folder {folder}" in err
    assert "Errno" not in err


def test_preview_includes_default_requests_for_local_models(
    machine, refresh_config
):
    values = yaml.safe_load(refresh_config.read_text())
    values["models"] = {
        "answer": {"device": "0"},
        "scope": {"use": "answer"},
        "reranker": {"device": "1"},
    }
    del values["requests"]
    refresh_config.write_text(yaml.safe_dump(values))
    code, out, err = invoke(refresh_config, "--check")
    assert (code, err) == (0, "")
    assert "7000 mCPU, 56064 MiB" in out
    assert "9100 mCPU, 58624 MiB" in out


def test_preview_counts_only_the_pods_that_run(machine, refresh_config):
    values = yaml.safe_load(refresh_config.read_text())
    values["refresh"]["files"] = {"per_night": 0}
    values["requests"]["web"]["memory"] = "512Mi"
    refresh_config.write_text(yaml.safe_dump(values))
    code, out, err = invoke(refresh_config, "--check")
    assert (code, err) == (0, "")
    assert "1850 mCPU, 5760 MiB" in out
    assert "2350 mCPU, 6784 MiB" in out
    assert "60.00 GB free" in out
    assert "This machine has" in out


@pytest.mark.parametrize("flags", [(), ("--check",)])
def test_install_needs_a_listener_for_public_entry(machine, file, flags):
    values = visitor_settings(file, "Turn on the entry")
    del values["entry"]["proxy"], values["images"]
    file.write_text(yaml.safe_dump(values))
    code, _, err = invoke(file, *flags)
    assert code == 1 and "entry.proxy" in err and "publicEntry" in err
    assert not machine.changes


def test_preview_shows_each_window_and_emergency_limits(machine, file):
    values = visitor_settings(file, "Turn on the entry")
    values["entryPolicy"].update(
        quota_per_guest=30,
        quota_guest_window_seconds=1800,
        session_window_seconds=7200,
    )
    file.write_text(yaml.safe_dump(values))
    code, out, err = invoke(file, "--check")
    assert (code, err) == (0, "")
    assert "30 / 1800 s" in out and "60 / 3600 s" in out
    assert "1000 / 7200 s" in out and "200 / 7200 s" in out


@pytest.mark.parametrize("flags", [(), ("--check",)])
def test_restart_rejects_missing_and_stateful_targets(machine, file, flags):
    for name in ("public-edge", "session-redis", "missing"):
        values = yaml.safe_load(file.read_text())
        values["restartNonce"] = {name: "restart-1"}
        file.write_text(yaml.safe_dump(values))
        code, _, err = invoke(file, *flags)
        assert code == 1 and "restartNonce" in err
        assert not machine.changes


def test_restart_only_reaches_the_final_web_pod(machine, file):
    file.write_text(file.read_text() + "restartNonce: {web: restart-1}\n")
    assert invoke(file, "--check")[0] == 0
    installed(file)
    _, _, _, manifests, _ = run.check_site(file, preview=True)
    first, final = map(commands._deployments, manifests)
    assert "web" not in first
    annotations = commands._template(final["web"])["metadata"]["annotations"]
    assert annotations["io.depositar.ai/restart-nonce"] == "restart-1"


@pytest.mark.parametrize("omit", ["filter", "types", "fields", "all"])
def test_site_defaults_and_normalization(machine, file, folder, omit):
    values = yaml.safe_load(file.read_text())
    site = values["site"]
    for key in ("filter", "types", "fields"):
        if key == omit or omit == "all":
            del site[key]
    site["address"] = "https://CKAN.Example.ORG/"
    values["storage"]["folder"] += "/"
    file.write_text(yaml.safe_dump(values))
    before = file.read_bytes()
    code, out, err = invoke(file, "--check")
    assert (code, err) == (0, "")
    assert "https://ckan.example.org." in out
    installed(file)
    assert file.read_bytes() == before
    assert (folder / "mark").exists()
    release_values = settings._release_values(
        "site", folder, ["-f", str(folder / "values.json"), "-f", str(file)]
    )
    original = yaml.safe_load(EXAMPLE.read_text())
    assert release_values["site"] == original["site"]
    assert release_values["storage"]["folder"] == str(folder)


def test_repeated_install_pins_the_same_pod_templates(machine, file, tmp_path):
    visitors = commands_under(
        "open-to-visitors.md", "Turn on the entry", "yaml"
    )
    values = yaml.safe_load(file.read_text()) | yaml.safe_load(visitors)
    values["entry"]["proxy"].update(
        clientFingerprints=["a" * 64], tls="office-tls"
    )
    values["images"]["frontMachineListener"] = RELEASE["images"][
        "frontMachineListener"
    ]
    file.with_name("mark.png").write_bytes(_png(192, bytes(193 * 192)))
    values["page"]["logo"] = "mark.png"
    file.write_text(yaml.safe_dump(values))
    runner = release.Release("depositarai", "depositarai", "")
    work = tmp_path / "release"
    work.mkdir()
    (work / "installed.json").write_text("{}")
    images = work / "images.json"
    images.write_text(json.dumps({"images": RELEASE["images"]}))

    def render_release(*flags):
        status, out, err = invoke(file, *flags)
        assert (status, err) == (0, "")
        if flags:
            assert out.endswith("The site now uses the new edge-key.\n")
        options = (
            "--set-string",
            f"sourceRevision={REVISION}",
            "-f",
            file.parent.parent / "site/values.json",
            "-f",
            file,
            "-f",
            images,
        )
        settings.main("depositarai", str(work), *map(str, options))
        files = ("-f", work / "normalized.json", "-f", work / "settings.json")
        args = (
            "depositarai",
            str(CHART),
            "--kube-version",
            KUBERNETES_VERSION,
            *map(str, files),
        )
        rows = release.release_workloads(
            runner.helm("template", *args), runner.namespace
        )
        pins = runner.pin_input_checksums(release._deployments(rows))
        final = runner.helm("template", *args, *pins)
        return {
            row["metadata"]["name"]: row["spec"]["template"]
            for row in release.release_workloads(final, runner.namespace)
            if row["kind"] in {"Deployment", "StatefulSet", "Job"}
        }

    def lookup(action, kind, name, *args, **kwargs):
        assert action == "get" and args[0] == "-o"
        row = machine.objects.get((kind, name), {})
        # A server-side apply can change metadata even on immutable objects.
        version = len(machine.changes) if row.get("immutable") else 1
        identity = f"{name} {version}"
        if ".immutable" in args[1] and row.get("immutable"):
            identity += " true"
        return identity.encode()

    with patch.object(runner, "kube", side_effect=lookup):
        before = render_release()
        assert {
            "office-origin",
            "public-edge",
            "conversation-api",
        } <= before.keys()
        assert render_release() == before
        for _ in range(2):
            after = render_release("--rotate", "edge-key")
            assert after["web"] != before["web"]
            assert after["public-edge"] != before["public-edge"]
            before = after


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
            for row in kubernetes_yaml.objects(text)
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


def test_each_volume_is_a_folder_that_stays(machine, folder, file, tmp_path):
    installed(file)
    made = machine.releases[-1][1]
    rows = [*kubernetes_yaml.objects(render(tmp_path, made, file))]
    volumes = [row for row in rows if row["kind"] == "PersistentVolume"]
    # Only the public entry counts the searches of each visitor.
    assert len(volumes) == len(inputs.VOLUMES) - 1
    for row in volumes:
        path = Path(row["spec"]["local"]["path"])
        assert path.parent == folder and path.is_dir()
        assert row["spec"]["persistentVolumeReclaimPolicy"] == "Retain"
        notes = row["metadata"]["annotations"]
        assert notes["helm.sh/resource-policy"] == "keep"


def test_refused_rotation_writes_nothing(machine, folder, refresh_config):
    installed(refresh_config)
    machine.values["inputs"]["sessionsCredentials"] = "operator"
    before = tree(folder)
    as_new(machine)
    for name in (
        "edge-key",
        "model-key",
        "api_key@2",
        "api_key",
        "session_redis_password",
    ):
        status, _, err = invoke(refresh_config, "--rotate", name)
        assert status and name not in err
        assert tree(folder) == before and not machine.changes


def test_only_one_key_that_install_made_is_changed(machine, folder, file):
    installed(file)
    name, key = "session_redis_password", folder / "private/api_key"
    foreign = inputs.secret("sessionsCredentials", {"other": b"words"})
    ref = foreign["metadata"]["name"]
    machine.objects["secret", ref] = foreign
    made = machine.values["inputs"]["sessionsCredentials"]

    def refuses(reason, *flags):
        before = tree(folder)
        as_new(machine)
        status, _, err = invoke(file, *flags)
        assert status and reason in err
        assert tree(folder) == before and not machine.changes

    refuses("one key at a time", "--rotate", "api_key", "--rotate", name)
    machine.values["inputs"]["sessionsCredentials"] = ref
    refuses("Choose a key made by install", "--rotate", name)
    machine.values["inputs"]["sessionsCredentials"] = made
    saved = key.read_bytes()
    key.unlink()
    refuses("Choose a key made by install", "--rotate", "api_key")
    inputs.write(key, saved.decode())
    status, out, _ = invoke(file, "--rotate", "api_key")
    assert not status and out.endswith("now uses the new api_key.\n")
    assert key.read_bytes() != saved


@pytest.mark.parametrize("suffix", ["", ".zh-TW"])
def test_the_guide_names_each_key_that_can_change(suffix):
    page = (inputs.ROOT / f"docs/guide/operations{suffix}.md").read_text()
    [section] = re.findall(
        r"install --rotate (?s:.*?)(?=\n## )", page, re.MULTILINE
    )
    names = {
        name
        for cell in re.findall(r"^\| (`.*?) \|", section, re.MULTILINE)
        for name in re.findall(r"`([^`]+)`", cell)
    }
    assert names == run.ROTATIONS.keys()


def test_a_stopped_rotation_names_the_way_on(machine, file):
    installed(file)
    with patch.object(inputs, "make_files", side_effect=KeyboardInterrupt):
        status, _, err = invoke(file, "--rotate", "api_key")
        assert status == 130
        assert "Install without --rotate goes on from here." in err
        _, _, err = invoke(file)
        assert "The same command goes on from here." in err


@pytest.mark.parametrize("stop", ["before", "after", "release"])
def test_resume_rotation(machine, folder, file, stop):
    installed(file)
    key = folder / "private/site/native-gateway.key"
    original_key = key.read_bytes()
    replace = os.replace

    def interrupt(source, target, **options):
        if target == key.name and stop == "before":
            raise SystemExit(137)
        replace(source, target, **options)
        if target == key.name and stop == "after":
            raise SystemExit(137)

    machine.fails = stop == "release"
    with patch.object(os, "replace", side_effect=interrupt):
        status, out, _ = invoke(file, "--rotate", "native-gateway")
    assert status == (1 if machine.fails else 137)
    assert "now uses" not in out
    saved = key.read_bytes()
    assert (saved == original_key) == (stop == "before")
    machine.fails = False
    installed(file)
    ref = machine.values["inputs"]["gatewayTLS"]
    data = machine.objects["secret", ref]["data"]
    cert = base64.b64decode(data["native-gateway.pem"])
    assert saved.startswith(key.read_bytes())
    assert base64.b64decode(data[key.name]) == key.read_bytes()
    assert openssl.run("x509", "-pubkey", "-noout", data=cert) == openssl.run(
        "pkey", "-pubout", data=key.read_bytes()
    )
    values = settings._release_values(
        "site", folder, ["-f", str(folder / "values.json"), "-f", str(file)]
    )
    assert not values["publicEntry"]["enabled"]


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


@pytest.mark.parametrize("key", inputs.SECRETS)
def test_a_deleted_secret_returns_from_the_private_files(
    machine, folder, file, key
):
    installed(file)
    name = machine.values["inputs"][key]
    original = machine.objects.pop(("secret", name))
    private = {
        Path(path).name: (folder / "private" / path).read_bytes()
        for path in inputs.SECRETS[key]
    }

    installed(file)
    assert machine.values["inputs"][key] == name
    restored = machine.objects["secret", name]
    assert restored == original
    assert {
        name: base64.b64decode(data) for name, data in restored["data"].items()
    } == private


def test_an_operator_change_to_index_users_survives_reinstallation(
    machine, folder, file
):
    installed(file)
    users = folder / "private/internal_users.yml"
    changed = users.read_bytes() + b"\n"
    users.write_bytes(changed)
    installed(file)
    name = machine.releases[-1][1]["inputs"]["catalogTLS"]
    data = machine.objects["secret", name]["data"]
    assert base64.b64decode(data["internal_users.yml"]) == changed


@pytest.mark.parametrize("key", ["withdrawals", "entryMode"])
def test_reinstall_never_resets_a_missing_switch(machine, file, key):
    installed(file)
    name = machine.values["inputs"][key]
    saved = machine.objects.pop(("configmap", name))
    as_new(machine)
    error = refused(file, machine)
    assert f"Restore the ConfigMap {name}" in error
    assert ("configmap", name) not in machine.objects
    machine.objects["configmap", name] = saved
    installed(file)
    assert machine.objects["configmap", name] == saved


def test_monitoring_guide_opens_metrics_to_one_release(
    machine, file, tmp_path
):
    installed(file)
    setting = commands_under(
        "monitoring.md", "1. Let it read the numbers", "yaml"
    )
    file.write_text(file.read_text() + "\n" + setting)
    installed(file)
    text = render(tmp_path, machine.values, file)
    (policy,) = (
        item
        for item in kubernetes_yaml.objects(text)
        if item["metadata"]["name"] == "conversation-api-metrics"
    )
    (rule,) = policy["spec"]["ingress"]
    (source,) = rule["from"]
    assert source["namespaceSelector"]["matchLabels"] == {
        "kubernetes.io/metadata.name": "metrics"
    }
    assert source["podSelector"]["matchLabels"] == {
        "app.kubernetes.io/name": "depositarai-observability",
        "app.kubernetes.io/instance": "metrics",
        "app.kubernetes.io/component": "metrics",
    }
    assert rule["ports"] == [{"port": 8000, "protocol": "TCP"}]
    assert not machine.timers


def test_reinstall_preserves_the_withdrawal_list(machine, file):
    installed(file)
    names = machine.values["inputs"]
    assert names["withdrawals"] == "withdrawals"
    listing = machine.objects.pop(("configmap", names.pop("withdrawals")))
    listing["metadata"]["name"] = "eligibility"
    names["eligibility"] = "eligibility"
    machine.objects["configmap", "eligibility"] = listing
    machine.objects["configmap", "withdrawals"] = {"data": {}}
    installed(file)
    assert machine.values["inputs"]["withdrawals"] == "eligibility"
    assert machine.objects["configmap", "withdrawals"] == {"data": {}}
    assert machine.objects["configmap", "eligibility"] == listing


@pytest.mark.parametrize("other", ["absent", "same", "different"])
def test_uninstalled_site_keeps_withdrawals(machine, file, other):
    installed(file)
    listing = machine.objects.pop(("configmap", "withdrawals"))
    listing["metadata"]["name"] = "eligibility"
    dataset = "a" * 8 + "-aaaa-aaaa-aaaa-" + "a" * 12
    entry = {"evidence": "manual", "observed_at": "2026-01-01T00:00:00Z"}
    listing["data"][eligibility.FILE_NAME] = eligibility.encode(
        1, {dataset: entry}
    ).decode()
    machine.objects["configmap", "eligibility"] = listing
    if other != "absent":
        copy_of_list = copy.deepcopy(listing)
        copy_of_list["metadata"]["name"] = "withdrawals"
        if other == "different":
            copy_of_list["data"][eligibility.FILE_NAME] = eligibility.encode(
                0, {}
            ).decode()
        machine.objects["configmap", "withdrawals"] = copy_of_list

    machine.helm.clear()
    machine.objects.pop(("service", "conversation-api"))
    machine.changes.clear()
    machine.releases.clear()
    if other == "different":
        error = refused(file, machine)
        assert "eligibility and withdrawals differ" in error
        assert "remove eligibility" in error
        return
    installed(file)
    name = machine.values["inputs"]["withdrawals"]
    assert name == ("eligibility" if other == "absent" else "withdrawals")
    assert machine.objects["configmap", name]["data"] == listing["data"]
    assert (("configmap", "withdrawals") in machine.objects) == (
        other == "same"
    )


def test_interruption_after_own_uninstall_keeps_the_old_list(machine, file):
    installed(file)
    listing = machine.objects.pop(("configmap", "withdrawals"))
    listing["metadata"]["name"] = "eligibility"
    names = machine.values["inputs"]
    names.pop("withdrawals")
    names["eligibility"] = "eligibility"
    machine.objects["configmap", "eligibility"] = listing

    def interrupt():
        if not machine.helm:
            raise KeyboardInterrupt

    with later(machine, 366):
        machine.before = interrupt
        assert invoke(file)[0] == 130
        assert "uninstall" in machine.changes and not machine.helm
        machine.before = lambda: None
        installed(file)
    assert machine.values["inputs"]["withdrawals"] == "eligibility"
    assert ("configmap", "withdrawals") not in machine.objects


def test_install_without_an_answer_then_add_one(
    machine, refresh_config, tmp_path
):
    file = refresh_config
    original = file.read_text()
    site = yaml.safe_load(original)
    key = machine.objects.pop(("secret", "model-key"))
    site["models"] = {"answer": None}
    file.write_text(yaml.safe_dump(site))
    status, preview, _ = invoke(file, "--check")
    assert status == 0
    assert "without a language model" in preview
    assert "no AI summary" in preview and "Without the reranker" in preview
    assert "Example Ltd." not in preview
    out = installed(file)
    assert "Search: words, meaning (literal search)" in out
    assert "Summary: off (models.answer: null)" in out
    text = render(tmp_path, machine.releases[-1][1], file)
    deployed = pods(text)
    assert "filtered-embedding" in deployed
    for name in ("answer-model", "scope-model", "reranker", "nvidia.com/gpu"):
        assert name not in text
    for name, flag in (
        ("web", "WEB_LITERAL_SEARCH"),
        ("conversation-api", "SEARCH_API_LITERAL_SEARCH"),
    ):
        env = deployed[name]["containers"][0]["env"]
        assert {"name": flag, "value": "1"} in env
    assert not machine.asked
    machine.copy.reset_mock()
    machine.fill.reset_mock()
    machine.objects["secret", "model-key"] = key
    file.write_text(original)
    installed(file)
    assert machine.asked
    machine.copy.assert_not_called()
    machine.fill.assert_not_called()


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
    assert status == 130
    assert err.startswith("\nThe same command goes on from here.\n")
    assert "step=install.catalog outcome=interrupted" in err.splitlines()[-1]
    machine.fill.side_effect = machine.build
    installed(file)
    only_index = [made.get("onlyIndex") for _, made, _ in machine.releases]
    assert only_index == [True, True, None]


@contextmanager
def later(machine, days):
    """Move the clock of the command, also for the certificates it makes."""

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(days)

    machine.days = days
    with (
        patch.object(inputs, "datetime", Later),
        patch.object(cluster, "datetime", Later),
        patch.object(nightly.status, "datetime", Later),
    ):
        yield
    machine.days = 0


@pytest.mark.parametrize("embedded", [True, False])
def test_renewed_server_leaves_the_refresh_copy_expiring(
    machine, refresh_config, folder, tmp_path, capsys, embedded
):
    def issue():
        return openssl.run(
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-subj",
            "/CN=fixture",
            "-days",
            "365",
            "-keyout",
            os.devnull,
        )

    def view(words, _options):
        assert words[1:10] == [
            "--kubeconfig",
            str(config_file),
            "--namespace",
            cluster.NAMESPACE,
            "config",
            "view",
            "--minify",
            "--flatten",
            "--raw",
        ]
        user = json.loads(Path(words[2]).read_bytes())["users"][0]["user"]
        if "client-certificate-data" in user:
            return user["client-certificate-data"].encode()
        return base64.b64encode(
            (config_file.parent / user["client-certificate"]).read_bytes()
        )

    config_file = tmp_path / "kubeconfig"
    copy_file = tmp_path / "copy"
    copy_file.write_bytes(issue())
    user = (
        {
            "client-certificate-data": base64.b64encode(
                copy_file.read_bytes()
            ).decode()
        }
        if embedded
        else {"client-certificate": copy_file.name}
    )
    config_file.write_text(json.dumps({"users": [{"user": user}]}))
    with patch.dict(os.environ, KUBECONFIG=str(config_file)):
        installed(refresh_config)
    config = folder / nightly.SETTINGS
    server = tmp_path / "server"
    with later(machine, 345):
        server.write_bytes(issue())
        assert not inputs.ends(server.read_bytes(), timedelta(days=90))
        assert inputs.ends(copy_file.read_bytes(), timedelta(days=30))
        capsys.readouterr()
        with (
            patch.object(refresh, "run", return_value={"status": "unchanged"}),
            # The simulated refresh has no routed SQLite export.
            patch.object(refresh.refresh_export, "write") as publish,
            patch.object(machine, "kubectl_", side_effect=view),
            patch.dict(os.environ, KUBECONFIG=str(server)),
        ):
            assert refresh.main([str(config), "--scheduled"]) == 0
        publish.assert_called_once_with(
            config, unittest.mock.ANY, scheduled=True
        )
        output = capsys.readouterr()
        report = json.loads(output.out)
        assert report["status"] == "unchanged"
        assert report["kubeconfig"] == {
            "code": "refresh_certificate_expiring",
            "days_left": 20,
        }
        record = json.loads(nightly.status.STATUS_FILE.read_bytes())
        assert record["kubeconfig"] == report["kubeconfig"]
        assert nightly.status.check() == "ok"
        assert nightly.status.check_certificate() == (
            "refresh_certificate_expiring"
        )


def test_two_runs_a_year_keep_all_certificates(machine, folder, monkeypatch):
    """No release refuses one, also if each run comes a month late."""
    # Only the date encoded in the PEM is fixed. Both programs still
    # compare it with the clock of each simulated day.
    expiry = functools.cache(openssl.expiry)
    monkeypatch.setattr(inputs, "expiry", expiry)
    monkeypatch.setattr(openssl, "expiry", expiry)
    gap, authorities = 184 + 31, set()
    for day in range(0, 12 * 365, gap):
        with later(machine, day):
            inputs.make_files(folder)
        secrets = {
            row["metadata"]["name"]: row
            for row in inputs.objects(folder).values()
            if row["kind"] == "Secret"
        }
        mounts = [{"name": name} for name in secrets]
        volumes = [
            {"name": name, "secret": {"secretName": name}} for name in secrets
        ]
        spec = {"containers": [{"volumeMounts": mounts}], "volumes": volumes}
        # The same certificates are in use until the next run.
        for then in (day, day + gap):
            report = certificate_check.inspect(
                [{"kind": "Pod", "spec": spec}],
                secrets.get,
                now=datetime.now(timezone.utc) + timedelta(then),
            )
            assert report["code"] == "ok", (then, report)
        authorities.add((folder / "private/index-ca/root-ca.pem").read_bytes())
    # A CA is valid for ten years, and stays for more than seven.
    assert len(authorities) == 2


@pytest.mark.parametrize(
    ("group", "name"),
    [("site", "public-entry"), ("hop", "public-edge-hop")],
)
def test_renew_each_expiring_certificate(machine, folder, file, group, name):
    installed(file)
    private = folder / "private"
    peers = tls.NATIVE_PEERS if group == "site" else tls.ENTRY_HOP_PEERS
    fresh = folder / "fresh"
    with later(machine, 335):
        tls.issue_generation(private / f"{group}-ca", fresh, peers, days=365)
        for path in fresh.glob(f"{name}.*"):
            path.replace(private / group / path.name)
    with later(machine, 355):
        installed(file)
        for peer in peers:
            pem = (private / group / f"{peer}.pem").read_bytes()
            assert not inputs.ends(pem, inputs.RENEW)


def test_a_new_certificate_is_not_replaced(machine, folder, file):
    installed(file)
    names = machine.releases[-1][1]["inputs"]
    with later(machine, 60):
        installed(file)
    assert machine.releases[-1][1]["inputs"] == names


def as_new(machine):
    """Forget what the machine did so far."""
    machine.releases.clear()
    machine.changes.clear()


@pytest.mark.parametrize("days", [364, 366])
def test_an_ended_certificate_of_the_index_is_replaced_first(
    machine, folder, file, tmp_path, days
):
    """Nothing can talk to the index, and its Pod is never ready again."""
    installed(file)
    before = tree(folder / "build")
    kept = {key for key in machine.objects if key[0] != "service"}
    as_new(machine)
    with later(machine, days):
        out = installed(file)
    ended = days > 365
    assert ("Removing the programs" in out) == ended
    assert ("uninstall" in machine.changes) == ended
    # The index runs with the new certificate before anybody asks it.
    only_index = [made.get("onlyIndex") for _, made, _ in machine.releases]
    assert only_index == ([True, None] if ended else [None])
    names = {made["inputs"]["catalogTLS"] for _, made, _ in machine.releases}
    assert len(names) == 1
    assert kept <= machine.objects.keys()
    assert tree(folder / "build") == before
    # Before that, the release looked at the settings of the whole site.
    assert len(machine.checks) == ended
    for made in machine.checks:
        text = render(tmp_path, made, file)
        last = render(tmp_path, machine.releases[-1][1], file)
        assert set(pods(text)) == set(pods(last))
        for image in RELEASE["images"].values():
            assert (image in text) == (image in last)


def test_a_new_ca_replaces_the_index_too(machine, folder, file):
    """No new program would trust the index that still runs."""
    installed(file)
    before = (folder / "private" / inputs.INDEX_CA).read_bytes()
    # Everything but the CA is new.
    with later(machine, 3100):
        with patch.object(inputs, "RENEW_CA", timedelta()):
            inputs.make_files(folder)
        for key, row in inputs.objects(folder).items():
            machine.objects["secret", row["metadata"]["name"]] = row
            machine.values["inputs"][key] = row["metadata"]["name"]
        installed(file)
    assert "uninstall" in machine.changes
    assert (folder / "private" / inputs.INDEX_CA).read_bytes() != before


def test_the_site_runs_on_if_the_next_one_cannot_start(machine, folder, file):
    installed(file)
    site = dict(machine.objects)
    as_new(machine)
    machine.unpublished = True
    with later(machine, 366):
        for _ in range(2):
            status, out, err = invoke(file)
            assert status == 1 and "the release failed" in err
            assert "Removing" not in out
    assert "uninstall" not in machine.changes and not machine.releases
    assert site.items() <= machine.objects.items()
    machine.unpublished = False
    with later(machine, 366):
        installed(file)
    assert "uninstall" in machine.changes


@contextmanager
def broken_openssl(machine, error):
    """Let no look at a certificate succeed."""
    real = machine.real

    def answer(words, **options):
        if words[0] == "openssl" and {"verify", "-noout"} & {*words}:
            raise error
        return real(words, **options)

    machine.real = answer
    yield
    machine.real = real


@pytest.mark.parametrize(
    "error",
    [
        FileNotFoundError(2, "No such file or directory", "openssl"),
        subprocess.TimeoutExpired("openssl", 15),
    ],
)
def test_without_openssl_nothing_is_replaced(machine, folder, file, error):
    installed(file)
    before = tree(folder / "private")
    as_new(machine)
    with broken_openssl(machine, error):
        assert "local_tls_openssl_failed" in refused(file, machine)
    assert tree(folder / "private") == before


def test_an_index_certificate_nobody_can_see_is_no_ended_one(
    machine, folder, file
):
    """Its Secret is gone, and the folder already has the next one."""
    installed(file)
    name = machine.values["inputs"]["catalogTLS"]
    del machine.objects["secret", name]
    as_new(machine)
    with later(machine, 366):
        status, _, err = invoke(file)
    assert status == 1 and f"the Secret {name} has no root-ca.pem" in err
    assert "uninstall" not in machine.changes and not machine.releases


@pytest.mark.parametrize("name", ["index/node.pem", inputs.INDEX_CA])
def test_a_certificate_nobody_can_read_is_no_ended_one(
    machine, folder, file, name
):
    installed(file)
    as_new(machine)
    real = Path.read_bytes

    def read(path):
        if path == folder / "private" / name:
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)

    with patch.object(Path, "read_bytes", read):
        assert "Permission denied" in refused(file, machine)


@pytest.mark.parametrize("days", [300, 366])
def test_with_the_refresh_an_ended_certificate_stops(
    machine, refresh_config, days
):
    installed(refresh_config)
    as_new(machine)
    with later(machine, days):
        status, _, err = invoke(refresh_config)
    ended = days > 365
    assert ("the certificate of the index has ended" in err) == ended
    assert (status, len(machine.releases)) == ((1, 0) if ended else (0, 1))
    assert "uninstall" not in machine.changes
    # The refresh of the next night still runs, and says it too.
    assert machine.timers


@pytest.mark.parametrize(
    ("kind", "name"),
    [
        ("Secret", "catalogtls"),
        ("Secret", "entrycredentials"),
        ("Secret", "querycredentials"),
        ("ConfigMap", "catalogsettings"),
    ],
)
def test_an_error_never_shows_a_password(machine, folder, file, kind, name):
    machine.refused = name
    status, out, err = invoke(file)
    assert status == 1
    assert f"Kubernetes didn't store the {kind} {name}-" in err
    # The reason stays, unless it can have the values of a Secret.
    assert ("The request is invalid" in err) == (kind != "Secret")
    shown = out + err
    for row in inputs.objects(folder).values():
        if row["kind"] == "Secret":
            assert not [
                value for value in row["data"].values() if value in shown
            ]


def test_the_namespace_is_never_default(machine, folder, file):
    with patch.object(run, "NAMESPACE", "default"):
        assert "a namespace of its own" in refused(file, machine)
    assert not list(folder.iterdir()) and not machine.programs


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
    other = space(**{run.FOLDER_LABEL: "another"})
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
        machine.objects[name] = space(**{run.FOLDER_LABEL: "another"})
        machine.owners[run.FOLDER_LABEL] = "another"

    machine.race = race
    status, _, _ = invoke(file)
    assert status == 1 and not machine.releases
    assert (
        machine.objects[name]["metadata"]["labels"][run.FOLDER_LABEL]
        == "another"
    )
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
    status, _, err = invoke(file)
    assert status == 1 and "the release failed. The lines above" in err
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


def replay_commands(real):
    """Reuse deterministic command output only within one restart test."""
    results = {}

    def replay(words, **options):
        if words[:4] == ["helm", *run.SCOPE, "template"]:
            # The checkout is fixed. The options chart and value files
            # are temporary, so compare their content, not their names.
            chart = Path(words[5])
            files = ()
            if chart != CHART:
                files = tuple(
                    (path.relative_to(chart), path.read_bytes())
                    for path in sorted(chart.rglob("*"))
                    if path.is_file()
                )
            arguments = tuple(
                (flag, Path(value).read_bytes() if flag == "-f" else value)
                for flag, value in zip(words[6::2], words[7::2], strict=True)
            )
            key = (tuple(words[:5]), files, arguments)
        elif words == ["openssl", "x509", "-noout", "-enddate"]:
            key = (tuple(words), options["input"])
        else:
            return real(words, **options)
        if key not in results:
            results[key] = real(words, **options)
        return results[key]

    return replay


@pytest.mark.parametrize("rebuild", [False, True])
def test_it_goes_on_from_every_step(machine, folder, file, tmp_path, rebuild):
    """A run can end before each step: what is there then is enough."""
    machine.real = replay_commands(machine.real)
    states = []
    if rebuild:
        machine.objects["secret", "password-of-the-old-site"] = {}
        inputs.write(folder / "mark", "new")
    else:
        file.write_text(file.read_text().replace(OFF, REFRESH))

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
    assert status == 1 and "the Secret named by keySecret has no key" in err
    assert not (folder / "private/api_key").exists()


def test_install_ends_with_only_public_fields(machine, file):
    private = "private input with spaces"
    versions = {
        "git": REVISION,
        "k3s": "k3s version v1.36.7+k3s1 (01234567)\ngo version go1.26",
        "helm": "v3.21.4+gabc1234",
        "nvidia-smi": "24576\n8192",
    }
    with (
        patch.object(
            commands,
            "_probe",
            side_effect=lambda *a: versions[a[0]],
        ),
        patch.object(
            run.settings, "site_overrides", side_effect=ValueError(private)
        ),
    ):
        status, _, err = invoke(file)
    assert status == 1
    assert err.splitlines()[-1] == (
        f"depositarAI step=install.settings outcome=failed commit={REVISION} "
        "k3s=v1.36.7+k3s1 helm=v3.21.4 cards=2 MiB=24576,8192"
    )

    with (
        patch.object(commands, "_probe", return_value=private),
        patch.object(
            run.settings, "site_overrides", side_effect=ValueError(private)
        ),
    ):
        status, _, err = invoke(file)
    assert status == 1
    assert err.splitlines()[-1] == (
        "depositarAI step=install.settings outcome=failed commit=? "
        "k3s=? helm=? cards=? MiB=?"
    )


@pytest.mark.parametrize("directory", [False, True])
def test_check_renders_both_manifests_without_touching_the_site(
    machine, file, directory
):
    before = file.read_bytes()
    status, out, err = invoke(file.parent if directory else file, "--check")
    assert (status, err) == (0, "")
    assert "Only this machine can open it" in out
    assert "Example Ltd." in out
    assert "Each question goes in full to Example Ltd." in out.splitlines()
    assert "no AI summary" in out and "Without the reranker" in out
    assert "Nothing updates the catalog" in out
    assert "5504 MiB" in out and "60 GB" in out
    assert "12 GB" in out and "80%" in out
    assert "Search steps" in out and "Lists:" not in out
    assert "including unused flows" in out and "summary (built-in)" in out
    assert "monitoring keeps no logs" in out
    assert "model-key" not in out and "models.example" not in out
    assert file.read_bytes() == before
    assert not machine.asked and not machine.changes
    assert not machine.copy.called
    assert all(
        "template" in words or "preview" in words for words in machine.programs
    )
    renders = [words for words in machine.programs if str(CHART) in words]
    assert len(renders) == 2
    for words in renders:
        assert words[words.index("--kube-version") + 1] == KUBERNETES_VERSION


def test_check_the_shipped_site(machine):
    status, out, err = invoke(EXAMPLE, "--check")
    assert (status, err) == (0, "")
    assert "the catalog at https://ckan.example.org" in out
    assert "Example Ltd." in out and "asks for data" in out
    assert "Example Ltd.." not in out
    assert "updated every night" in out and "every hour" in out
    assert "monitoring keeps no logs" in out


@pytest.mark.parametrize("shared", [True, False])
def test_check_who_receives_the_question(machine, file, shared):
    values = yaml.safe_load(file.read_text())
    values["monitoringKeepsLogs"] = True
    values.pop("site")
    values["models"] = {
        "scope": {"use": "answer"} if shared else values["models"]["answer"]
    }
    file.write_text(yaml.safe_dump(values))
    status, out, err = invoke(file, "--check")
    assert (status, err) == (0, "")
    assert "the catalog at https://data.depositar.io" in out
    assert "Each question goes in full to your answer model." in out
    assert ("Example Ltd." in out) is not shared
    check = (
        "checks whether it asks for data" if shared else "checks the subject"
    )
    assert check in out and "reranker" not in out
    assert "monitoring keeps logs" in out
    assert "The AI summary comes from your answer model." in out


def test_check_uses_the_final_web_and_api_settings(machine, file, monkeypatch):
    render_phase = run._render
    rendered = {
        "WEB_ANSWER_PROVIDER": "Rendered service",
        "SEARCH_API_SCOPE_USE": "",
    }

    def changed(values, made):
        rows = render_phase(values, made)
        for row in rows:
            if row["kind"] == "Deployment":
                [container] = row["spec"]["template"]["spec"]["containers"]
                for entry in container["env"]:
                    if entry["name"] in rendered:
                        entry["value"] = rendered[entry["name"]]
        return rows

    monkeypatch.setattr(run, "_render", changed)
    status, out, err = invoke(file, "--check")
    assert (status, err) == (0, "")
    assert "Rendered service" in out and "Example Ltd." in out


@pytest.mark.parametrize("flags", [(), ("--check",)])
@pytest.mark.parametrize("contact", ["name: Reader", "email: a@example.org"])
def test_contact_and_resources_fail_before_writes(
    machine, file, folder, flags, contact
):
    text = file.read_text().replace("cpu: 250m", "cpu: 999000m")
    file.write_text(text + f"\noperator: {{{contact}}}\n")
    status, _, err = invoke(file, *flags)
    assert status == 1
    assert "operator.name" in err and "operator.email" in err
    assert err.count("requests.web.cpu") == 1
    assert not machine.changes and not machine.asked
    assert not machine.copy.called and not list(folder.iterdir())


def test_check_needs_helm_even_without_a_cluster(machine, file, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda _: None)
    status, _, err = invoke(file, "--check")
    assert status == 1 and "k3s-release-tools.sh" in err
    assert not machine.programs


def test_wrong_settings_stop_first(machine, folder, file):
    file.write_text(
        file.read_text().replace("monitoringKeepsLogs:", "monitorring:")
    )
    assert "Unknown setting" in refused(file, machine)
    assert not list(folder.iterdir())


def test_copied_defaults_stop_before_install_changes_anything(machine, file):
    file.write_bytes((CHART / "values.yaml").read_bytes())
    error = refused(file, machine)
    for path in (
        "onlyIndex",
        "prepared",
        "identity.uid",
        "identity.manifest",
        "inputs.entryTLS",
        "inputs.queryCredentials",
        "placement.nodeName",
        "refresh.slot",
        "storage.bundle",
        "agents.services",
        "inputChecksums",
        "sourceRevision",
    ):
        assert f"{path}: " in error
    assert "Delete it from your settings" in error
    assert "inputs.catalogDownload" not in error
    assert not machine.asked
    assert all(words[0] == "helm" for words in machine.programs)


def test_old_names_and_empty_values_stop_together(machine, file):
    with file.open("a") as settings_file:
        settings_file.write(
            "cutover: {refreshSlot: null, office: {settings: private}}\n"
            "inputs: {catalogTLS: '', catalogDownload: cache}\n"
            "images: {web: private, frontMachineListener: pin}\n"
            "onlyIndex: false\n"
        )
    error = refused(file, machine)
    for path in (
        "refresh.slot",
        "entry.proxy.settings",
        "inputs.catalogTLS",
        "images.web",
        "onlyIndex",
    ):
        assert f"{path}: " in error
    assert "private" not in error
    assert "frontMachineListener" not in error
    assert "catalogDownload" not in error


def test_blank_tables_cannot_remove_generated_values(machine, file):
    text = file.read_text().replace(OFF, "refresh: ''")
    file.write_text(text + "inputs:\nidentity: null\n")
    error = refused(file, machine)
    for path in ("inputs", "identity", "refresh"):
        assert f"{path}: " in error


def test_a_site_can_name_its_embedding_and_download(machine, file):
    digest = "a" * 64
    with file.open("a") as settings_file:
        settings_file.write(
            f"identity: {{embeddingManifest: {digest}}}\n"
            "inputs: {catalogDownload: cache}\n"
        )
    installed(file)
    assert machine.releases[-1][1]["identity"]["embeddingManifest"] == digest


@pytest.mark.parametrize("flags", [(), ("--check",)])
def test_the_download_needs_the_claim_of_the_refresh(machine, file, flags):
    with file.open("a") as settings_file:
        settings_file.write("inputs: {catalogDownload: anything}\n")
    code, _, err = invoke(file, *flags)
    assert code == 1
    assert "inputs.catalogDownload must be cache or empty" in err
    assert not machine.changes and not machine.releases


def test_install_reads_old_settings_without_editing_the_file(machine, file):
    original = file.read_text().replace("monitoringKeepsLogs:", "monitoring:")
    file.write_text(original + "cutover: {enabled: true}\n")
    lines = installed(file).splitlines()
    assert (
        lines.count("monitoring: use monitoringKeepsLogs by 2027-03-31.") == 1
    )
    assert lines.count("cutover.enabled: remove by 2027-03-31.") == 1
    assert file.read_text() == original + "cutover: {enabled: true}\n"
    assert machine.releases[-1][1]["placement"]["nodeName"]


def test_settings_without_a_folder_are_refused(machine, file):
    text = file.read_text().replace("  folder:", "  index:")
    file.write_text(text)
    assert machine.releases == []
    status, _, err = invoke(file)
    assert status == 1 and "storage" in err


def test_two_cards_install_and_warm_only_the_answer(
    machine, folder, refresh_config, tmp_path, monkeypatch
):
    file = refresh_config
    example = commands_under(
        "models.md", "Use two cards in one machine", "yaml"
    )
    cards = yaml.safe_load(example)
    site = yaml.safe_load(file.read_text())
    site["models"] = cards["models"]
    site["requests"].update(cards["requests"])
    file.write_text(yaml.safe_dump(site))
    del machine.objects["secret", "model-key"]
    code, out, err = invoke(file, "--check")
    assert (code, err) == (0, "")
    assert "13696 MiB" in out and "15232 MiB" in out
    assert "3450 mCPU" in out and "74 GB" in out
    assert "14000000000 bytes" in refused(file, machine)
    shutil.disk_usage.return_value.free = 74_000_000_000
    fetch = unittest.mock.Mock()
    monkeypatch.setattr(preparation, "fetch", fetch)

    def warm(words: list[str]):
        assert words == [
            "service/conversation-api",
            "--",
            "python",
            "-m",
            "depositarai.operations.shared.runtime_probe",
            "--answer-only",
        ]
        assert "onlyIndex" not in machine.values
        return b'{"status":"ready"}'

    probe = unittest.mock.Mock(side_effect=warm)
    monkeypatch.setattr(machine, "exec", probe, raising=False)
    out = installed(file)
    probe.assert_called_once()
    assert model_policy.ANSWER_MODEL_DIGEST in out
    fetch.assert_called_once_with(folder / "models/api", answer_only=True)
    assert not machine.asked
    text = render(tmp_path, machine.values, file)
    assert validate(text).returncode == 0
    workloads = pods(text)
    assert "scope-model" not in workloads
    assert "nvidia.com/gpu" not in text
    for name, device in (("answer-model", "0"), ("reranker", "1")):
        pod = workloads[name]
        assert pod["runtimeClassName"] == "nvidia"
        [container] = pod["containers"]
        env = {e["name"]: e["value"] for e in container["env"]}
        assert env["NVIDIA_VISIBLE_DEVICES"] == device
        assert container["resources"]["requests"]["memory"] == "4Gi"
    [answer] = workloads["answer-model"]["containers"]
    assert answer["image"] == RELEASE["images"]["scope-model"]
    assert {"name": "OLLAMA_NO_CLOUD", "value": "1"} in answer["env"]
    assert {
        "name": "model-cache",
        "mountPath": "/models",
        "subPath": "api",
        "readOnly": True,
    } in answer["volumeMounts"]
    ingress = [
        row["spec"]["ingress"]
        for row in kubernetes_yaml.objects(text)
        if row["kind"] == "NetworkPolicy"
        and row["spec"]["podSelector"]
        .get("matchLabels", {})
        .get("app.kubernetes.io/component")
        == "answer-model"
        and "ingress" in row["spec"]
    ]
    [[rule]] = ingress
    [peer] = rule["from"]
    labels = peer["podSelector"]["matchLabels"]
    assert labels["app.kubernetes.io/component"] == "conversation-api"
    assert rule["ports"] == [{"port": 11434}]
    assert "conversation-api-to-answer-address" not in text

    probe.side_effect = subprocess.CalledProcessError(1, "exec")
    status, out, err = invoke(file)
    assert status == 1 and "kubectl exec failed" in err
    assert "The site runs" not in out


def test_a_model_that_cannot_do_the_work_stops_first(machine, folder, file):
    machine.reply = refusal(401)
    assert (
        "models.answer failed: the service refused the key"
        in refused_probe(file, machine)
    )
    assert (folder / "mark").exists()
    assert not machine.copy.called
    assert not (folder / "private/api_key").exists()


def test_no_key_goes_over_http_to_the_internet(machine, file):
    address = "http://models.example/v1"
    file.write_text(file.read_text().replace(f"https{address[4:]}", address))
    refused(file, machine)
    assert machine.asked == []


def test_only_other_models_are_asked_again(machine, file):
    installed(file)
    # The certificates can be renewed while the service is away.
    machine.reply = refusal(500)
    installed(file)
    assert machine.asked == ["https://models.example/v1/chat/completions"]
    text = file.read_text().replace("name-of-the-model", "another-model")
    file.write_text(text)
    assert "the service failed (HTTP 500)" in invoke(file)[2]
    assert len(machine.asked) == 2


def templates(machine, tmp_path, file):
    """Compare the whole Pod template, including its annotations."""
    text = render(tmp_path, machine.releases[-1][1], file)
    return {
        row["metadata"]["name"]: row["spec"]["template"]
        for row in kubernetes_yaml.objects(text)
        if row["kind"] in {"Deployment", "StatefulSet", "Job"}
    }


def replace_key(machine, name, key):
    data = {"key": base64.b64encode(key.encode()).decode()}
    machine.objects["secret", name] = {"data": data}


@pytest.mark.parametrize("role", ["answer", "scope", "summary"])
def test_only_the_api_restarts_with_the_tested_key(
    machine, tmp_path, file, role
):
    settings = yaml.safe_load(file.read_text())
    roles = settings["models"]
    roles["reranker"]["enabled"] = True
    for other in ("scope", "summary"):
        roles[other] = roles["answer"] | {"keySecret": f"{other}-key"}
        replace_key(machine, f"{other}-key", other)
    file.write_text(yaml.safe_dump(settings))
    installed(file)
    before = templates(machine, tmp_path, file)
    name = roles[role]["keySecret"]
    key = "new-example-value"
    replace_key(machine, name, key + "\n")
    machine.questions.clear()
    out = installed(file)
    [question] = machine.questions
    assert dict(question.headers)["Authorization"] == f"Bearer {key}"
    body = json.loads(question.body)
    if role == "answer":
        assert "kind" in str(body["response_format"])
    else:
        assert body["messages"] == check_model_service.QUESTION["messages"]
    after = templates(machine, tmp_path, file)
    assert {n for n in before if before[n] != after[n]} == {"conversation-api"}
    volumes = after["conversation-api"]["spec"]["volumes"]
    [mounted] = [v for v in volumes if v["name"] == f"{role}-model-key"]
    version = mounted["secret"]["secretName"]
    stored = machine.objects["secret", version]
    assert stored["immutable"]
    assert base64.b64decode(stored["data"]["key"]) == key.encode()
    shown = out + str(machine.programs) + str(machine.values) + str(after)
    assert key not in shown and stored["data"]["key"] not in shown
    assert sha256(key.encode()).hexdigest()[:16] not in shown
    machine.reply = refusal(500)
    for same in (key, key + "\n"):
        replace_key(machine, name, same)
        installed(file)
        assert templates(machine, tmp_path, file) == after
    assert machine.questions == [question]


def test_disabled_summary_needs_no_key_or_question(machine, file, tmp_path):
    values = yaml.safe_load(file.read_text())
    roles = values["models"]
    roles["summary"] = roles["answer"] | {
        "address": "https://summary.example/v1",
        "provider": "Summary service",
        "keySecret": "summary-key",
    }
    file.write_text(yaml.safe_dump(values))
    status, out, err = invoke(file, "--check")
    assert (status, err) == (0, "")
    assert "models.summary has no effect" in out
    assert "Summary service" not in out
    replace_key(machine, "summary-key", "example")
    assert "models.summary has no effect" in installed(file)
    assert not any("summary-key" in words for words in machine.programs)
    assert len(machine.questions) == 1
    assert "summary-key" not in machine.values["inputs"]["serviceKeys"]
    assert "summary-model-key" not in str(templates(machine, tmp_path, file))

    roles["reranker"]["enabled"] = True
    file.write_text(yaml.safe_dump(values))
    assert "Summary service" in invoke(file, "--check")[1]
    installed(file)
    assert machine.asked[-1] == "https://summary.example/v1/chat/completions"
    assert "summary-model-key" in str(templates(machine, tmp_path, file))


@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize("interrupted", [False, True])
def test_a_refused_replacement_stops_even_before_rollback(
    machine, file, folder, status, interrupted
):
    installed(file)
    if interrupted:
        machine.helm.append("pending-upgrade")
    as_new(machine)
    key = "refused-example-value"
    replace_key(machine, "model-key", key)
    machine.reply = HTTPResponse(status, (), key.encode(), "")
    before = tree(folder)
    result, out, err = invoke(file)
    assert result == 1 and not machine.changes and not machine.releases
    assert tree(folder) == before
    assert "refused the key" in err and "models.answer.keySecret" in err
    assert key not in out + err


def test_a_missing_secret_leaves_the_site_running(machine, file, folder):
    installed(file)
    as_new(machine)
    del machine.objects["secret", "model-key"]
    before = tree(folder)
    assert "the Secret named by keySecret has no key" in refused(file, machine)
    assert tree(folder) == before


def test_the_api_gets_the_key_that_passed_even_if_the_source_changes(
    machine, file, tmp_path
):
    installed(file)
    replace_key(machine, "model-key", "tested-key")
    send = machine.send

    def change(request, **limits):
        replace_key(machine, "model-key", "untested-key")
        return send(request, **limits)

    machine.send = change
    installed(file)
    after = templates(machine, tmp_path, file)
    volumes = after["conversation-api"]["spec"]["volumes"]
    [volume] = [v for v in volumes if v["name"] == "answer-model-key"]
    name = volume["secret"]["secretName"]
    data = machine.objects["secret", name]["data"]
    assert base64.b64decode(data["key"]) == b"tested-key"
    machine.reply = refusal(401)
    as_new(machine)
    assert "refused the key" in refused(file, machine)


def test_the_same_key_has_a_private_name_on_each_site(machine, folder, file):
    installed(file)
    version = machine.values["inputs"]["serviceKeys"]["model-key"]
    other = folder.parent / "other"
    (other / "private").mkdir(parents=True, mode=0o700)
    inputs.write(other / "private" / inputs.KEY_SALT, "0" * 64)
    row = inputs.service_keys(other, {"model-key": "key"})["model-key"]
    assert row["metadata"]["name"] != version
    assert (
        sha256(compact_json(row["data"]) + b"\n").hexdigest()[:16]
        not in version
    )


def test_install_refuses_a_manual_override_of_the_tested_key(machine, file):
    name = "servicekey-" + "f" * 64
    with file.open("a") as settings:
        settings.write(f"inputs: {{serviceKeys: {{model-key: {name}}}}}\n")
    assert "inputs.serviceKeys: the commands set this" in refused(
        file, machine
    )
    assert not machine.questions


def test_two_runs_never_work_in_one_folder(machine, folder, file):
    with private_io.locked_directory(folder):
        assert "Another install or the nightly" in refused(file, machine)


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
    given = yaml.safe_load(file.read_text())["site"]
    # The catalog stays the same under another title, so nobody needs it here.
    assert given == site
    [(program, words)] = [call.args for call in again.call_args_list]
    assert (program, words) == (sys.executable, [program, *sys.orig_argv[1:]])
    assert not machine.releases


def test_withdraw_on_a_site_without_timers(machine, folder, file):
    installed(file)
    config = folder / nightly.SETTINGS
    settings = json.loads(config.read_text())
    assert settings["environment"]["SITE_NAMESPACE"] == run.NAMESPACE
    assert settings["root"] == str(folder)
    assert settings["seed"]["manifest"] == RECORD["manifest"]
    assert not (folder / STATE).exists()
    assert not units.user_unit_directory().exists()
    name = inputs.LISTS["withdrawals"]
    listing = machine.objects["configmap", name]
    listing["metadata"].update(uid="list", resourceVersion="1")
    dataset = "00000000-0000-4000-8000-000000000001"

    def publish(*args, body):
        assert args[:3] == ("patch", "configmap", name)
        listing["data"][eligibility.FILE_NAME] = body[-1]["value"]

    cluster = unittest.mock.Mock()
    cluster.deadline = float("inf")
    pod = {
        "containers": [
            {
                "volumeMounts": [
                    {
                        "name": "eligibility",
                        "readOnly": True,
                        "mountPath": str(eligibility.CONTAINER_ROOT),
                    }
                ]
            }
        ],
        "volumes": [{"name": "eligibility", "configMap": {"name": name}}],
    }
    deployment = {"spec": {"template": {"spec": pod}}}
    service = machine.objects["service", "conversation-api"]
    service["metadata"] = {"uid": "fixture-service"}
    cluster.get.side_effect = [
        service,
        deployment,
        listing,
    ]
    cluster.endpoints.return_value = [cluster.target.return_value]
    cluster.version.return_value = {
        "catalog_manifest_sha256": RECORD["manifest"]
    }
    cluster.call.side_effect = publish
    with (
        patch.object(
            visibility.refresh_cluster, "Cluster", return_value=cluster
        ),
        patch.object(
            visibility,
            "catalog_datasets",
            return_value={dataset: visibility.Dataset("a", "a", "a")},
        ),
        patch.object(visibility.refresh_export, "replace_outdated"),
        patch.object(sys, "argv", ["depositarai.py"]),
    ):
        assert (
            cli.main(
                ["withdrawals", str(config), "add", "--dataset-name", "a"]
            )
            == 0
        )
    installed(file)
    cluster.target.assert_called_once_with(
        {**settings["seed"], "slot": "first"}
    )
    saved = machine.objects["configmap", name]["data"][eligibility.FILE_NAME]
    assert eligibility.parse(saved.encode()).ids == {dataset}
    assert not machine.timers and not (folder / STATE).exists()


def test_install_uses_first_only_for_a_new_site(machine, file):
    installed(file)
    assert machine.values["refresh"]["slot"] == "first"
    machine.values["refresh"] = {"slot": "seed"}
    machine.objects["service", run.API]["spec"]["selector"][SLOT] = "seed"
    installed(file)
    assert machine.values["refresh"]["slot"] == "seed"


def test_the_refresh_starts_with_the_first_installation(
    machine, folder, refresh_config
):
    out = installed(refresh_config)
    assert machine.timers
    assert out.endswith(
        commands_under("install.md", "Start the installation", "text")
    )
    # Until then, the site has only its first catalog.
    assert [scope[2] for scope, _, _ in machine.releases] == ["", ""]
    state = json.loads((folder / STATE).read_text())
    settings = json.loads((folder / nightly.SETTINGS).read_text())
    assert state["active"] == {**settings["seed"], "slot": "first"}
    assert state["service_uid"] == "service-1"
    assert state["catalog_switch"]["day"] is None
    assert settings["seed"]["revision"] == REVISION
    assert settings["seed"]["vectors_sha256"] == "3"
    # This volume of the chart is the folder `cache` in the root.
    assert settings["cache_claim"] in inputs.VOLUMES
    assert settings["root"] == str(folder)
    # The hourly check writes its file before the first refresh.
    (folder / "cache/download").mkdir()
    with cache.locked_cache(folder / "cache"):
        pass


def test_a_later_run_leaves_the_catalog_to_the_refresh(
    machine, folder, refresh_config
):
    installed(refresh_config)
    state = json.loads((folder / STATE).read_text())
    state["active"]["slot"] = "0123456789abcdef"
    inputs.write(folder / STATE, json.dumps(state))
    service = machine.objects["service", "conversation-api"]
    service["spec"]["selector"][SLOT] = "0123456789abcdef"
    # Only the refresh needs this file now, and it has its own copy.
    (folder / catalog.RECORD).unlink()
    text = refresh_config.read_text().replace(
        REFRESH, f"{REFRESH[:-1]}, {FILES}}}"
    )
    refresh_config.write_text(text)
    machine.copy.reset_mock()
    machine.fill.reset_mock()
    installed(refresh_config)
    assert machine.releases[-1][0][2] == str(folder) and machine.timers
    assert json.loads((folder / STATE).read_text()) == state
    settings = json.loads((folder / nightly.SETTINGS).read_text())
    assert settings["files"] == {"per_night": 0}
    machine.copy.assert_not_called()
    machine.fill.assert_not_called()


def test_the_settings_turn_the_refresh_off(machine, folder, refresh_config):
    installed(refresh_config)
    refresh_config.write_text(refresh_config.read_text().replace(REFRESH, OFF))
    installed(refresh_config)
    assert machine.releases[-1][0][2] == str(folder) and not machine.timers


def test_turning_off_the_refresh_also_stops_a_lone_hourly_check(
    machine, refresh_config
):
    installed(refresh_config)
    # The operator stopped the nightly timer before a repair.
    machine.timers, machine.hourly_only = False, True
    refresh_config.write_text(refresh_config.read_text().replace(REFRESH, OFF))
    installed(refresh_config)
    assert not machine.hourly_only


def test_a_machine_that_cannot_start_the_timers_says_so(
    machine, refresh_config
):
    """The site runs then, and the next run tries the timers again."""
    machine.no_manager = True
    for _ in range(2):
        status, _, err = invoke(refresh_config)
        assert status == 1 and "the timers of the refresh don't start" in err
        assert machine.helm[-1] == "deployed" and not machine.timers
    machine.no_manager = False
    installed(refresh_config)
    assert machine.timers


@pytest.mark.parametrize("switch", [REFRESH, OFF])
def test_a_release_that_fails_leaves_the_timers_on(
    machine, refresh_config, switch
):
    """For example, a night broke off, and its slot is still pending."""
    installed(refresh_config)
    refresh_config.write_text(
        refresh_config.read_text().replace(REFRESH, switch)
    )
    machine.fails = True
    assert invoke(refresh_config)[0] == 1 and machine.timers
    machine.fails = False
    installed(refresh_config)
    assert machine.timers == (switch == REFRESH)


def test_a_run_that_broke_off_leaves_no_timer_that_nobody_turns_off(
    machine, folder, refresh_config
):
    """The command ends as soon as systemd has the first timer."""

    def end():
        if machine.timers:
            raise KeyboardInterrupt

    machine.before = end
    status, _, err = invoke(refresh_config)
    assert status == 130 and machine.timers
    assert "step=install.refresh outcome=interrupted" in err.splitlines()[-1]
    machine.before = lambda: None
    refresh_config.write_text(refresh_config.read_text().replace(REFRESH, OFF))
    installed(refresh_config)
    assert not machine.timers and (folder / STATE).exists()


def test_vectors_of_another_image_keep_the_refresh_off(
    machine, folder, refresh_config
):
    """A refresh would mix the vectors of both images in one index."""
    refresh_config.write_text(refresh_config.read_text().replace(REFRESH, OFF))
    installed(refresh_config)
    machine.image = "ollama@sha256:" + "5" * 64
    refresh_config.write_text(refresh_config.read_text().replace(OFF, REFRESH))
    for _ in range(2):
        status, _, err = invoke(refresh_config)
        assert status == 1 and "the timers of the refresh don't start" in err
        assert machine.helm[-1] == "deployed" and not machine.timers
        assert (folder / units.COMPARED).read_text() == DIGEST


def test_a_second_install_cannot_claim_the_timers_during_the_first(
    machine, folder, refresh_config, tmp_path
):
    with nightly.reserve_timers(tmp_path / "other"):
        assert "another site here has the nightly refresh" in refused(
            refresh_config, machine
        )
    assert not list(folder.iterdir())


def test_an_hourly_unit_alone_still_belongs_to_its_site(
    machine, folder, refresh_config
):
    installed(refresh_config)
    directory = units.user_unit_directory()
    service = directory / units.SERVICE
    hourly = directory / units.VISIBILITY
    rendered = units.render_units(
        inputs.ROOT,
        Path(sys.executable),
        Path("/srv/library") / nightly.SETTINGS,
    )
    hourly.write_bytes(rendered[units.VISIBILITY])
    service.unlink()
    machine.timers, machine.hourly_only = False, True
    machine.releases.clear()
    machine.changes.clear()
    assert "another site here has the nightly refresh" in refused(
        refresh_config, machine
    )
    assert machine.hourly_only
    assert hourly.read_bytes() == rendered[units.VISIBILITY]


def test_two_sites_never_share_the_timers(machine, folder, refresh_config):
    """The units have fixed names, so the second site would take them away."""
    installed(refresh_config)
    unit = units.user_unit_directory() / units.SERVICE
    unit.write_text(unit.read_text().replace(str(folder), "/srv/library"))
    machine.releases.clear()
    machine.changes.clear()
    reason = "another site here has the nightly refresh"
    assert reason in refused(refresh_config, machine)
    refresh_config.write_text(refresh_config.read_text().replace(REFRESH, OFF))
    installed(refresh_config)
    assert machine.timers


@pytest.mark.parametrize("missing", ["folder", "lingering"])
def test_without_two_commands_of_the_page_it_stops_first(
    machine, file, tmp_path, missing
):
    """Otherwise, nights would stop after the logout, or fail unseen."""
    if missing == "folder":
        (tmp_path / "result").rmdir()
    else:
        (tmp_path / pwd.getpwuid(os.getuid()).pw_name).unlink()
    text = file.read_text()
    file.write_text(text.replace(OFF, REFRESH))
    assert "isn't prepared for the nightly refresh" in refused(file, machine)
    file.write_text(text)
    installed(file)


def test_a_wrong_limit_for_the_files_stops_first(machine, refresh_config):
    text = refresh_config.read_text().replace(
        REFRESH, "refresh: {enabled: true, files: {night: 0}}"
    )
    refresh_config.write_text(text)
    error = refused(refresh_config, machine)
    assert "refresh.files: Unknown setting night (site.yaml: line " in error


@pytest.mark.parametrize("name", ["minutes", "mebibytes", "pause_seconds"])
def test_only_the_file_count_can_be_zero(machine, refresh_config, name):
    text = refresh_config.read_text().replace(
        REFRESH, f"refresh: {{enabled: true, files: {{{name}: 0}}}}"
    )
    refresh_config.write_text(text)
    assert f"files.{name}: expected an integer of 1 or more" in refused(
        refresh_config, machine
    )


@pytest.mark.parametrize(
    ("status", "good"),
    [("pending-upgrade", "deployed"), ("failed", "superseded")],
)
def test_a_refreshed_site_goes_back_before_reading_its_settings(
    machine, folder, refresh_config, status, good
):
    installed(refresh_config)
    slot = "0123456789abcdef"
    state = json.loads((folder / STATE).read_text())
    state["active"]["slot"] = slot
    inputs.write(folder / STATE, json.dumps(state))
    service = machine.objects["service", "conversation-api"]
    service["spec"]["selector"][SLOT] = slot
    # The release synced the slot before starting the interrupted upgrade.
    machine.saved[2] = copy.deepcopy(machine.values)
    machine.saved[3] = copy.deepcopy(machine.values)
    machine.saved[3]["refresh"]["slot"] = slot
    if status == "failed":
        # The previous chart still calls this slot cutover.refreshSlot.
        old = machine.saved[3]
        old["cutover"] = {
            "nodeName": old.pop("placement")["nodeName"],
            "refreshSlot": old.pop("refresh")["slot"],
        }
    machine.helm = ["superseded", "superseded", good, status]
    machine.values["inputs"]["catalogTLS"] = "never-stored"
    machine.programs.clear()
    as_new(machine)

    installed(refresh_config)
    assert machine.changes.count("rollback") == 1
    assert "uninstall" not in machine.changes
    assert len(machine.releases) == 1 and machine.timers
    assert json.loads((folder / STATE).read_text()) == state
    commands = [words[3:] for words in machine.programs if words[0] == "helm"]
    rollback = commands.index(["rollback", "depositarai", "3"])
    for words in commands[:rollback]:
        if words[:2] == ["get", "values"]:
            assert words[3:5] == ["--revision", "3"]


def test_the_release_itself_goes_on_with_the_slot_of_the_refresh(
    machine, folder, refresh_config
):
    installed(refresh_config)
    slot = "0123456789abcdef"
    state = json.loads((folder / STATE).read_text())
    state["active"]["slot"] = slot
    inputs.write(folder / STATE, json.dumps(state))
    machine.objects["service", "conversation-api"]["spec"]["selector"] = {
        SLOT: slot
    }
    # The newest good revision still names `first`, which has no programs.
    machine.saved[2] = copy.deepcopy(machine.values)
    machine.helm.append("pending-upgrade")
    machine.values["refresh"]["slot"] = slot
    machine.syncs_slot = True
    as_new(machine)

    installed(refresh_config)
    assert "rollback" not in machine.changes and len(machine.releases) == 1


def test_a_refreshed_site_without_a_good_revision_stops(
    machine, refresh_config
):
    installed(refresh_config)
    machine.helm = ["failed", "pending-upgrade"]
    as_new(machine)
    status, _, err = invoke(refresh_config)
    assert status == 1 and "no good Helm revision" in err
    assert not machine.changes and not machine.releases


def test_it_never_moves_the_visitors_of_a_refreshed_site(
    machine, folder, refresh_config
):
    """The record of the refresh is gone, and the last release broke off."""
    installed(refresh_config)
    (folder / STATE).unlink()
    service = machine.objects["service", "conversation-api"]
    service["spec"]["selector"][SLOT] = "0123456789abcdef"
    machine.helm.append("pending-upgrade")
    as_new(machine)
    status, _, err = invoke(refresh_config)
    assert status == 1 and not machine.releases
    assert "rollback" not in machine.changes
    assert "k3s_refresh_journal_missing" in err
    assert "Put the newest copy back" in err


@pytest.mark.parametrize("flags", [(), ("--check",)])
def test_old_setting_names_are_checked_before_writes(machine, file, flags):
    values = yaml.safe_load(file.read_text())
    values["site"]["title"] = values["page"].pop("title")
    values["monitoring"] = values.pop("monitoringKeepsLogs")
    values["storage"]["quota"] = "512Mi"
    values["entryPolicy"] = {
        "session_limit": 7,
        "quota_individual_window_seconds": 7200,
        "tightened_quotas": {"session_limit": 4},
    }
    legacy = yaml.safe_dump(values)
    file.write_text(legacy)
    code, out, err = invoke(file, *flags)
    assert code == 0, err
    lines = (out + err).splitlines()
    for old in (
        "site.title",
        "monitoring",
        "storage.quota",
        "entryPolicy.session_limit",
        "entryPolicy.quota_individual_window_seconds",
        "entryPolicy.tightened_quotas.session_limit",
    ):
        assert lines.count(f"{old}: use {RENAMES[old]} by 2027-03-31.") == 1
    assert file.read_text() == legacy
    if flags:
        assert not machine.changes and not machine.asked
        assert out.startswith("The site searches the catalog")


def test_check_names_every_replacement_in_the_previous_release(machine, file):
    # Include release-owned keys. The check must name their replacements
    # before it refuses them in an install file.
    values = yaml.safe_load(file.read_text())
    values["site"]["title"] = values["page"].pop("title")
    values["monitoring"] = values.pop("monitoringKeepsLogs")
    for old, new in RENAMES.items():
        target = values
        *parts, key = old.split(".")
        for part in parts:
            target = target.setdefault(part, {})
        target.setdefault(key, True if new is None else "")
    file.write_text(yaml.safe_dump(values))
    code, _, err = invoke(file, "--check")
    assert code == 1 and "Delete it from your settings" in err
    for old, new in RENAMES.items():
        action = f"use {new}" if new else "remove"
        assert err.splitlines().count(f"{old}: {action} by 2027-03-31.") == 1
    assert not machine.changes and not machine.asked


@pytest.mark.parametrize("flags", [(), ("--check",)])
def test_old_name_errors_use_the_current_setting(machine, file, flags):
    legacy = file.read_text().replace(
        "monitoringKeepsLogs: false", "monitoring: [invalid]"
    )
    file.write_text(legacy)
    code, _, err = invoke(file, *flags)
    assert code == 1 and "monitoringKeepsLogs" in err
    assert not machine.changes and not machine.asked
    assert file.read_text() == legacy


def test_unusable_plan_stops_before_rollback_or_catalog(machine, file):
    machine.reply = completion(
        '{"reply":{"topic":null,"kind":"clarify","roles":{}}}'
    )
    err = refused_probe(file, machine)
    assert "usable" in err and "models.answer" in err
    assert "Site: install.prepare" in err
    assert "Search: Unknown" in err and "Summary: Unknown" in err
    assert not machine.copy.called
    assert len(machine.questions) == 1
    assert not machine.probe_objects


def test_install_disables_default_account_tokens(machine, file):
    account = machine.objects["serviceaccount", "default"]
    account["automountServiceAccountToken"] = True
    installed(file)
    assert account["automountServiceAccountToken"] is False


def test_install_reports_the_checked_site(machine, file):
    out = installed(file)
    assert "Site: reachable" in out
    assert "Search: words, meaning" in out
    assert "Summary: off (models.reranker.enabled=false)" in out
    assert len(machine.questions) == 1


@pytest.mark.parametrize("upgrade", [False, True])
def test_api_network_check_is_isolated_and_removed(machine, file, upgrade):
    if upgrade:
        installed(file)
        machine.probe_history.clear()
        machine.asked.clear()
    file.write_text(
        file.read_text().replace(
            "https://models.example/v1", "http://ollama.models.svc:11434/v1"
        )
    )
    installed(file)
    assert not machine.probe_objects
    [pod] = [row for row in machine.probe_history if row["kind"] == "Pod"]
    labels = pod["metadata"]["labels"]
    assert "app.kubernetes.io/component" not in labels
    spec = pod["spec"]
    affinity = spec["affinity"]["nodeAffinity"]
    required = affinity["requiredDuringSchedulingIgnoredDuringExecution"]
    [term] = required["nodeSelectorTerms"]
    assert term["matchFields"] == [
        {"key": "metadata.name", "operator": "In", "values": ["node-1"]}
    ]
    assert not spec["automountServiceAccountToken"]
    assert "volumes" not in spec
    [worker] = spec["containers"]
    assert worker["image"] == RELEASE["images"]["conversation-api"]
    policies = [
        row["spec"]
        for row in machine.probe_history
        if row["kind"] == "NetworkPolicy"
    ]
    assert all(p["podSelector"]["matchLabels"] == labels for p in policies)
    assert machine.probe_history[-1] == pod
    assert len(policies) == 3
    [deny] = [p for p in policies if "Ingress" in p["policyTypes"]]
    assert not deny.get("ingress")
    assert not deny.get("egress")
    assert all(p["policyTypes"] == ["Egress"] for p in policies if p != deny)
    assert "models" in str(policies)
    assert machine.asked == [
        "http://ollama.models.svc:11434/v1/chat/completions"
    ]
    assert "Bearer" not in str(machine.programs)
    assert "Bearer" not in str(machine.probe_history)


@pytest.mark.parametrize("kind", ["NetworkPolicy", "Pod"])
def test_lost_create_reply_removes_the_object(
    machine, file, monkeypatch, kind
):
    real = machine.network

    def lost(action, words, options):
        reply = real(action, words, options)
        if action == "create" and json.loads(options["input"])["kind"] == kind:
            raise subprocess.CalledProcessError(1, words)
        return reply

    monkeypatch.setattr(machine, "network", lost)
    assert "Check the model test Pod" in refused_probe(file, machine)
    assert not machine.probe_objects
    assert not machine.asked


def test_failed_exec_does_not_report_a_bad_model_reply(
    machine, file, monkeypatch
):
    real = machine.network

    def failed(action, words, options):
        if action == "exec":
            raise subprocess.CalledProcessError(
                1, words, stderr=b"private diagnostic"
            )
        return real(action, words, options)

    monkeypatch.setattr(machine, "network", failed)
    err = refused_probe(file, machine)
    assert "Check the model test Pod" in err
    assert "private diagnostic" not in err
    assert not machine.probe_objects and not machine.asked


@pytest.mark.parametrize("refused_key", [False, True])
def test_slow_deletion_preserves_the_model_result(
    machine, file, monkeypatch, refused_key
):
    real = machine.network

    def slow(action, words, options):
        if action == "delete" and words[0] == "pod":
            pod = machine.probe_objects[words[1]]
            grace = pod["spec"].get("terminationGracePeriodSeconds", 30)
            if refused_key or grace + 1 > options["timeout"]:
                raise subprocess.TimeoutExpired(words, options["timeout"])
        return real(action, words, options)

    monkeypatch.setattr(machine, "network", slow)
    if refused_key:
        machine.reply = refusal(401)
        assert "refused the key" in invoke(file)[2]
        assert all(
            obj["kind"] == "Pod" for obj in machine.probe_objects.values()
        )
    else:
        installed(file)
        assert not machine.probe_objects


def test_restart_clears_only_the_previous_check(machine, file, monkeypatch):
    real = machine.network

    def disconnected(action, words, options):
        if action == "delete" and words[0] != "pod,networkpolicy":
            raise subprocess.TimeoutExpired(words, options["timeout"])
        return real(action, words, options)

    with monkeypatch.context() as patcher:
        patcher.setattr(machine, "network", disconnected)
        assert invoke(file)[0] == 1
    labels = machine.objects["namespace", "depositarai"]["metadata"]["labels"]
    assert run.FOLDER_LABEL in labels
    old = machine.probe_objects
    assert {obj["kind"] for obj in old.values()} == {"Pod", "NetworkPolicy"}
    assert all(
        obj["metadata"]["labels"]["depositarai-model-check"] == "true"
        for obj in old.values()
    )
    old["other"] = {"kind": "Pod", "metadata": {"labels": {}}}
    installed(file)
    assert list(old) == ["other"]
    assert len(machine.asked) == 2


def test_model_image_guard_uses_the_site_image_disk(
    machine, file, monkeypatch, tmp_path
):
    disk = str(tmp_path / "images")
    monkeypatch.setenv("K3S_IMAGE_STORE", disk)
    installed(file)
    assert [
        words[5]
        for words in machine.programs
        if len(words) > 4 and words[4] == "guard"
    ] == [disk]


def test_model_image_has_the_release_pull_window(machine, file, monkeypatch):
    real = machine.network

    def pulling(action, words, options):
        if action == "wait":
            assert "--timeout=30m" in words
            assert options["timeout"] > 30 * 60
            pod = machine.probe_objects[words[1].removeprefix("pod/")]
            assert pod["spec"]["activeDeadlineSeconds"] > 30 * 60
        return real(action, words, options)

    monkeypatch.setattr(machine, "network", pulling)
    assert "Waiting for the Pod that tests the model" in installed(file)


@pytest.mark.parametrize("flags", [(), ("--check",)])
@pytest.mark.parametrize(
    ("extra", "key"),
    [
        ("yes: one\ntrue: two\n", "true"),
        ("0x10: one\n'16': two\n", "16"),
        ("'refresh': {enabled: true}\n", "refresh"),
        ("---\nrefresh: {enabled: true}\n", "refresh"),
        ("---\n", "document"),
    ],
)
def test_site_requires_one_definition(machine, file, flags, extra, key):
    before = file.read_text()
    file.write_text(before + extra)
    code, _, err = invoke(file, *flags)
    assert code == 1
    assert file.name in err and key in err
    line = len(before.splitlines()) + len(extra.splitlines())
    assert f"line {line}" in err
    assert not machine.programs and not machine.changes


def test_site_keeps_aliases_and_merge_overrides(machine, file):
    original = file.read_text().replace(
        "publicEntry: {enabled: false}",
        "publicEntry: &off {enabled: false}",
    )
    file.write_text(
        original.replace(OFF, "refresh: {<<: *off, enabled: true}")
    )
    code, out, err = invoke(file, "--check")
    assert (code, err) == (0, "")
    assert "updated every night" in out and "every hour" in out


@pytest.mark.parametrize("flags", [(), ("--check",)])
@pytest.mark.parametrize(
    ("old", "new", "field"),
    [
        ("model-key", "MARKER_MARKER", "models.answer.keySecret"),
        (
            "models.example/v1",
            "models.example/?token=MARKER_MARKER",
            "models.answer.address",
        ),
        ("model-key", "[MARKER_MARKER", "YAML"),
        ("monitoringKeepsLogs", "MARKER_MARKER", "setting"),
        ("model-key", "MARKER_MARKER\n    other: value", "keySecret"),
        ("model-key", "MARKER_MARKER\n    api: openai", "api"),
    ],
)
def test_settings_do_not_print_secrets(machine, file, flags, old, new, field):
    file.write_text(file.read_text().replace(old, new))
    status, out, err = invoke(file, *flags)
    assert status == 1 and not machine.changes
    assert "MARKER_MARKER" not in out + err
    assert field in err
    if field == "models.answer.keySecret":
        assert "Kubernetes Secret" in err and "key entry" in err


def test_a_pasted_key_that_looks_like_a_name_stays_private(machine, file):
    marker = "invented-marker-79"
    file.write_text(file.read_text().replace("model-key", marker))
    status, out, err = invoke(file)
    assert status == 1 and not machine.changes
    assert marker not in out + err
    assert "keySecret" in err


@pytest.mark.parametrize("flags", [(), ("--check",)])
@pytest.mark.parametrize(
    ("setting", "field", "choice"),
    [
        ("refresh:", "refresh", "true or false"),
        ("refresh:\n  enabled:", "refresh.enabled", "true or false"),
        ("refresh: {enabled: null}", "refresh.enabled", "true or false"),
        ("models:\n  answer: # unfinished", "models.answer", "null"),
        ("models: {<<: {answer: }}", "models.answer", "null"),
        ("models: {<<: {answer: &a }, answer: *a}", "models.answer", "null"),
        (
            "refresh: {files: {per_night: 1}}",
            "refresh.enabled",
            "true or false",
        ),
        ("models: {answer: }", "models.answer", "null"),
    ],
)
def test_blank_settings_require_a_choice(
    machine, file, flags, setting, field, choice
):
    values = yaml.safe_load(file.read_text())
    del values["refresh"], values["models"]
    file.write_text(yaml.safe_dump(values) + setting + "\n")
    code, _, err = invoke(file, *flags)
    assert code == 1 and not machine.changes
    assert field in err and choice in err
    assert "the commands set this" not in err


@pytest.mark.parametrize("answer", ["null", "~", "NULL"])
def test_explicit_null_still_disables_the_model(machine, file, answer):
    values = yaml.safe_load(file.read_text())
    del values["models"]
    file.write_text(yaml.safe_dump(values) + f"models: {{answer: {answer}}}")
    code, out, err = invoke(file, "--check")
    assert (code, err) == (0, "")
    assert "without a language model" in out
