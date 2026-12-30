"""A machine that answers kubectl, Helm and the shell in place of a real one.

Helm is real: it merges the settings, and renders what a release would install.
"""

import base64
import io
import json
import os
import re
import subprocess
import sys
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml

from depositarai.api import check_model_service
from depositarai.api.shared.model_service import ModelService
from depositarai.catalog import embedding
from depositarai.operations import cli
from depositarai.operations.catalog.access import BINDING_NAME, SECRET_NAME
from depositarai.operations.catalog.build_index import COMPLETION
from depositarai.operations.deployment.install import (
    catalog,
    inputs,
    nightly,
    run,
)
from depositarai.operations.deployment.refresh import cluster
from depositarai.operations.deployment.refresh.record import (
    SLOT,
    STATE,
)
from depositarai.operations.deployment.release import (
    settings,
    units,
)
from depositarai.operations.models import preparation
from depositarai.operations.shared import kubernetes_yaml
from depositarai.serialization import compact_json
from depositarai.transport.http import HTTPResponse
from tests.deployment.k3s.chart.render import (
    CHART,
    DEPLOY,
    FIXTURE,
    KUBERNETES_VERSION,
)
from tests.support.handbook import commands_under
from tests.support.service_forms import good_reply

EXAMPLE = DEPLOY / "k3s/my-site/site.yaml"
[REFRESH] = re.findall("^refresh: .*", EXAMPLE.read_text(), re.M)
OFF = "refresh: {enabled: false}"
# The questions of the installer to an answer model that writes no summary
FORMS = 6
REVISION = "c" * 40
RECORD = {
    "bundle_id": "1" * 64,
    "manifest": "2" * 64,
    "documents": 2,
    "chunks": 3,
}
DIGEST = "sha256:" + "4" * 64
RECIPE = "5" * 64  # of the image of the embedding in this version
IMAGE = f"ollama:{RECIPE}@{DIGEST}"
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
        self.reply = None  # another one than that of a good service
        self.probe_objects = {}
        self.probe_history = []
        self.releases = []
        self.checks = []
        self.changes = []
        self.programs = []
        self.image_disks = {}  # the folder that each guard measures
        self.record = RECORD
        self.fails = False
        self.cards = []  # the name of each card that the driver finds
        self.unpublished = False  # main has no images of this commit yet
        self.no_manager = False  # systemd doesn't run for this user
        self.image = IMAGE  # of the model for the vectors in this version
        self.timers = False  # whether those of the refresh are on
        self.switched = {}  # the last command for each timer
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
            self.image_disks["model check"] = words[5]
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
        reply = self.reply or good_reply(json.loads(request.body))
        return HTTPResponse(reply.status, (), reply.body, request.url)

    def nvidia_smi_(self, words, _options):
        assert words == ["nvidia-smi", "-L"]
        return "".join(
            f"GPU {number}: NVIDIA Example (UUID: {name})\n"
            for number, name in enumerate(self.cards)
        )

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
        rendered = units.render_units(
            inputs.ROOT, Path(words[-2]), file, units.start_time(settings)
        )
        directory = units.user_unit_directory()
        directory.mkdir(parents=True, exist_ok=True)
        for name in (units.SERVICE, *map(units._timer, units.SERVICES)):
            (directory / name).write_bytes(rendered[name])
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
        assert words[4:-1] == ["--now"]
        assert (units.user_unit_directory() / words[-1]).exists()
        self.hourly_only = False
        self.timers = words[3] == "enable"
        self.switched[words[-1]] = words[3]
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
            roles, settings = data
            service = ModelService(**settings)
            found = check_model_service.fault(roles, service, self)
            return compact_json(found)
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
                if kind not in {"namespace", "runtimeclass"}
            ).encode()
        row = self.objects.get(tuple(what))
        if row is None:
            return b""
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
        self.image_disks["release"] = options["env"]["K3S_IMAGE_STORE"]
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


def as_new(machine):
    """Forget what the machine did so far."""
    machine.releases.clear()
    machine.changes.clear()


def tree(root):
    """Return the content of each file, and the name of each folder."""
    return {
        path.relative_to(root): path.is_file() and path.read_bytes()
        for path in root.rglob("*")
    }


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


def download_reranker(machine, folder, home):
    """Run the commands of the guide with a stand-in for each download."""
    checkout = home / "depositarAI"
    tool = checkout / "scripts/ci/install/install-common.sh"
    tool.parent.mkdir(parents=True)
    tool.write_text(
        '[[ $1 == https://huggingface.co/*/resolve/*/"${3##*/}" ]] &&\n'
        '[[ $2 =~ ^[0-9a-f]{64}$ ]] && echo weights > "$3"\n'
    )
    (checkout / "deploy").symlink_to(DEPLOY)
    commands = commands_under("../../../deploy/models/README.md", "Reranker")
    assert commands.count("/srv/depositarai/") == 1
    machine.real(
        ["bash", "-c", commands.replace("/srv/depositarai", str(folder))],
        env={"HOME": str(home), "PATH": os.environ["PATH"]},
        check=True,
        timeout=30,
    )
    manifest = (DEPLOY / "models/serving-manifest.json").read_bytes()
    rows = json.loads(manifest)
    for row in rows:
        for item in row.get("model_files", []):
            item["sha256"] = sha256(b"weights\n").hexdigest()
    fake = home / "deploy/models/serving-manifest.json"
    fake.parent.mkdir(parents=True, exist_ok=True)
    fake.write_text(json.dumps(rows))


def reranker_on_a_card(machine, folder, home):
    """Prepare the files and the card as the guide says."""
    download_reranker(machine, folder, home)
    machine.objects["runtimeclass", "nvidia"] = {"handler": "nvidia"}
    machine.cards = ["GPU-0a"]
    return {"enabled": True, "device": "0"}


def _manifest(weights):
    digest = "sha256:" + sha256(weights).hexdigest()
    record = {"digest": digest, "size": len(weights)}
    return json.dumps({"config": record, "layers": [record]}).encode()


BASE_MANIFEST = sha256(_manifest(b"base")).hexdigest()
R07_MANIFEST = sha256(_manifest(b"r07")).hexdigest()


def model_folder(folder, weights=b"base"):
    """Give a site a small embedding model with both of its manifests."""
    for path in preparation.embedding_manifest_paths(embedding.MODEL):
        file = folder / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(_manifest(weights))
    blob = folder / "blobs" / f"sha256-{sha256(weights).hexdigest()}"
    blob.parent.mkdir(exist_ok=True)
    blob.write_bytes(weights)
