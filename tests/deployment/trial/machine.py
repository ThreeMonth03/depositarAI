"""A stand-in for the graphics card, the cluster, Helm and all downloads."""

import gzip
import io
import json
import os
import shutil
import tempfile
import time
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import DEFAULT, Mock, patch

import yaml

from depositarai.catalog.bundle import DOCUMENTS_NAME
from depositarai.operations import capacity, cli, image_registry, recipe_hash
from depositarai.operations.catalog import access
from depositarai.operations.deployment.trial import (
    checks,
    commands,
    models,
    run,
)
from depositarai.operations.shared.paths import repository_root
from depositarai.site import __file__ as site_module

NAMESPACE = "depositarai-shadow"
REVISION = "c" * 40
# It can differ from the name of the node.
HOSTNAME = {"kubernetes.io/hostname": "fixture.example.test"}
CARD = "NVIDIA GeForce RTX 5090, 32607, 32000"
SITE = Path(site_module).with_name("site.json").read_text()
CATALOG = {
    "identity": {"bundle": "1" * 64, "manifest": "2" * 64},
    "catalogStaging": {
        "sourceRevision": REVISION,
        "sourceArchiveSHA256": "3" * 64,
        "documentCount": 2,
        "vectorChunkCount": 3400,
        "knownID": "fixture-101",
    },
}
IMAGES = {
    name: f"ghcr.io/fixture/{name}@sha256:{'5' * 64}"
    for name in json.loads((repository_root() / recipe_hash.BAKE).read_text())[
        "group"
    ]["k3s"]["targets"]
}
COMPLETE = {"status": "vectors-complete"}
CHECKPOINT = {"status": "checkpoint"}


class Machine:
    """Answer the programs as a machine with an empty cluster would."""

    def __init__(self):
        self.cards = [CARD]
        self.missing_programs = set()
        self.calls = []
        self.objects = {}
        self.values = None
        # What each run of the Job prints before it ends
        self.job_outputs = [json.dumps(COMPLETE)]
        self.replies = {"result": {"status": "ok", "search": {"cards": [1]}}}
        node = {
            "metadata": {"name": "fixture", "labels": dict(HOSTNAME)},
            "status": {
                "conditions": [{"type": "Ready", "status": "True"}],
                "nodeInfo": {
                    "machineID": checks.MACHINE_ID.read_text().strip()
                },
                "allocatable": {"cpu": "8", "memory": "32000000Ki"},
            },
        }
        self.objects["node", "fixture"] = node
        self.objects["runtimeclass", "nvidia"] = {"metadata": {}}
        self.objects["namespace", "kube-system"] = {
            "metadata": {"uid": "first-cluster"}
        }

    @property
    def node(self):
        return self.objects["node", "fixture"]

    def which(self, name):
        return None if name in self.missing_programs else f"/bin/{name}"

    def run(self, *command, data="", env=None, timeout=60):
        words = [str(word) for word in command]
        self.calls.append(words)
        tool = words[0]
        if "first-catalog" in words:
            tool = words[words.index("first-catalog") + 1]
        return getattr(self, tool.replace("-", "_"))(words[1:], data, env)

    def nvidia_smi(self, words, data, env):
        return "".join(f"{card}\n" for card in self.cards)

    def htpasswd(self, words, data, env):
        assert data not in words
        return f"admin:$2y$12${'x' * 53}\n\n"

    def bash(self, words, data, env):
        Path(words[-1]).write_text("download")
        return ""

    def download(self, words, data, env):
        assert json.loads(env["DEPOSITAR_SITE"])
        [cache] = [w.partition("=")[2] for w in words if "--cache=" in w]
        bundle = Path(cache) / "bundle"
        bundle.mkdir()
        with gzip.open(bundle / DOCUMENTS_NAME, "wt") as stream:
            stream.write('{"title": "River water"}\n')
        # The catalog seals it.
        bundle.chmod(0o500)
        return json.dumps({"bundle_path": str(bundle), "values": CATALOG})

    def create_user(self, words, data, env):
        [folder] = [w.partition("=")[2] for w in words if "--folder=" in w]
        for name in (access.BINDING_NAME, access.SECRET_NAME):
            (Path(folder) / name).write_text("4" * 64)
            (Path(folder) / name).chmod(0o600)
        return "{}"

    def helm(self, words, data, env):
        files = [w.partition("=")[2] for w in words if "--values=" in w]
        self.values = json.loads(Path(files[-1]).read_text())
        [switches] = [w.partition("=")[2] for w in words if "--set=" in w]
        job = self.objects.pop(("job", "catalog-staging"), None)
        if "catalogStaging.enabled=true" in switches:
            suspend = "catalogStaging.suspend=true" in switches
            job = job or {"status": {}}
            job["spec"] = {"suspend": suspend}
            if not suspend:
                job["status"]["conditions"] = [
                    {"type": "Complete", "status": "True"}
                ]
            self.objects["job", "catalog-staging"] = job
        self.objects["pod", "opensearch-search-0"] = {
            "metadata": {"name": "opensearch-search-0"},
            "status": {"podIP": "192.0.2.7"},
        }
        return ""

    def kubectl(self, words, data, env):
        assert words[:2] == ["--namespace", NAMESPACE]
        action, *rest = words[2:]
        return getattr(self, f"kubectl_{action}")(rest, data)

    def kubectl_get(self, words, data):
        kind, name = words[:2]
        if name == "--output=json":
            rows = [
                item
                for (of, _), item in self.objects.items()
                if of == kind.removesuffix("s")
            ]
            return json.dumps({"items": rows})
        if found := self.objects.get((kind, name)):
            return json.dumps(found)
        if "--ignore-not-found" in words:
            return ""
        raise commands.TrialError(f"kubectl failed: {kind} {name} not found")

    def kubectl_apply(self, words, data):
        for item in yaml.safe_load_all(data):
            key = item["kind"].lower(), item["metadata"]["name"]
            self.objects[key] = item
        return ""

    def kubectl_label(self, words, data):
        _, name, label = words
        labels = self.objects["node", name]["metadata"]["labels"]
        key, _, value = label.partition("=")
        if value:
            labels[key] = value
        else:
            del labels[key.removesuffix("-")]
        return ""

    def kubectl_logs(self, words, data):
        return self.job_outputs.pop(0)

    def kubectl_delete(self, words, data):
        kind, *names = (w for w in words if not w.startswith("--"))
        kind = {"pv": "persistentvolume"}.get(kind, kind)
        for name in names:
            self.objects.pop((kind, name), None)
        if kind == "namespace":
            kept = {"node", "runtimeclass", "persistentvolume", "namespace"}
            self.objects = {
                key: item
                for key, item in self.objects.items()
                if key[0] in kept
            }
        return ""

    def site(self, method, path, body=None, token=None):
        """Answer as the website."""
        self.calls.append([method, path])
        reply = {"token": "t"} if path == "/api/session" else self.replies
        return 200, None, json.dumps(reply).encode()

    def step(self, *words):
        """Tell where a call stands that has these words, or None."""
        for position, call in enumerate(self.calls):
            if all(any(word in part for part in call) for word in words):
                return position
        return None


class TrialCase(TestCase):
    """Run the command on a stand-in, without a cluster and a network."""

    def setUp(self):
        # Every folder on the way must belong to this user or to root.
        self.root = Path(
            self.enterContext(tempfile.TemporaryDirectory())
        ).resolve()
        self.folder = self.root / "trial"
        self.site_file = self.root / "site.json"
        self.site_file.write_text(SITE)
        self.machine = Machine()
        self.enterContext(
            patch.dict(os.environ, KUBECONFIG="fixture", clear=False)
        )
        # Some systems let the group change every new file.
        self.addCleanup(os.umask, os.umask(0o002))
        disk = SimpleNamespace(free=100 * checks.GB)
        self.revision = self.replace(
            checks, "require_clean_revision", return_value=REVISION
        )
        self.replace(run, "require_clean_revision", return_value=REVISION)
        self.replace(commands, "run", side_effect=self.machine.run)
        self.replace(shutil, "which", side_effect=self.machine.which)
        self.disk = self.replace(shutil, "disk_usage", return_value=disk)
        self.replace(run, "_way_in", nullcontext)
        # subprocess sleeps too, so don't replace the whole module.
        self.clock = Mock(monotonic=time.monotonic)
        self.replace(commands, "time", self.clock)
        self.replace(capacity, "Site", return_value=self.machine.site)
        self.images = self.replace(
            image_registry,
            "release_images",
            return_value=IMAGES,
        )
        self.fetch = self.replace(models.preparation, "fetch")
        self.replace(models.preparation, "import_embedding")
        self.digest = self.replace(models.preparation, "checked_file")
        self.replace(
            models.preparation, "SCOPE_WEIGHTS_URL", "https://example.test/m"
        )

    def replace(self, owner, name, new=DEFAULT, **options):
        return self.enterContext(patch.object(owner, name, new, **options))

    def invoke(self, *arguments):
        """Return the status, the output and the errors of the command."""
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                status = cli.main(["trial", *map(str, arguments)]) or 0
            except SystemExit as stopped:
                status = stopped.code
        return status, out.getvalue(), err.getvalue()

    def start(self, *options):
        return self.invoke(
            "start",
            f"--folder={self.folder}",
            f"--site={self.site_file}",
            *options,
        )

    def started(self):
        status, out, err = self.start("--yes")
        self.assertEqual((0, ""), (status, err))
        return out

    def refused(self, *options):
        """Start, and return the reason why it doesn't work."""
        status, _, err = self.start(*options)
        self.assertEqual(1, status)
        return err

    def assert_untouched(self):
        self.assertFalse(self.folder.exists())
        for word in ("apply", "helm", "label", "bash", "download"):
            self.assertIsNone(self.machine.step(word), word)
