"""The folders, checks and parallel requests of the models in the cluster."""

import json
import os
import subprocess
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path

from depositarai.model_policy import SCOPE_MODEL, SCOPE_MODEL_DIGEST
from depositarai.operations.shared import kubernetes_yaml

from .render import (
    DEPLOY,
    OnlyIndexChart,
    RenderedChart,
    helm,
)


def take_back(entries, changed):
    """Undo these variables, so that a test can compare all the rest."""
    for entry in [*entries]:
        if entry["name"] == "OLLAMA_NUM_PARALLEL":
            entry["value"] = "1"
        elif entry["name"] in changed:
            entries.remove(entry)


class ModelStoreTests(RenderedChart):
    def test_inference_model_store_bootstrap(self):
        """Ollama keeps its writable store beside the read-only models."""
        for role in ("scope-model", "answer-model"):
            with self.subTest(role=role):
                _, container = self.containers[role]
                self.assertEqual(["/bin/sh", "-ec"], container["command"])
                self.assertEqual(
                    [
                        "mkdir -p /tmp/ollama-models && "
                        "ln -snf /models/blobs /models/manifests "
                        "/tmp/ollama-models && exec ollama serve"
                    ],
                    container["args"],
                )
                env = {
                    item["name"]: item["value"] for item in container["env"]
                }
                self.assertEqual("/tmp/ollama-models", env["OLLAMA_MODELS"])
                self.assertEqual("1", env["OLLAMA_NOPRUNE"])


class EmbeddingTests(OnlyIndexChart):
    def test_ollama_model_roots_use_writable_scratch(self):
        seen = set()
        rendered = helm()
        self.assertEqual(0, rendered.returncode, rendered.stderr)
        for workload in kubernetes_yaml.objects(rendered.stdout):
            if workload["kind"] not in {"Deployment", "StatefulSet"}:
                continue
            pod = workload["spec"]["template"]["spec"]
            volumes = {volume["name"]: volume for volume in pod["volumes"]}
            for container in pod.get("initContainers", []) + pod["containers"]:
                env = {
                    item["name"]: item["value"]
                    for item in container.get("env", [])
                }
                if "OLLAMA_MODELS" not in env:
                    continue
                name = container["name"]
                seen.add(name)
                with self.subTest(container=name):
                    mounts = container["volumeMounts"]
                    model_root = Path(env["OLLAMA_MODELS"])
                    covering = [
                        mount
                        for mount in mounts
                        if model_root.is_relative_to(mount["mountPath"])
                    ]
                    self.assertTrue(covering)
                    scratch = max(
                        covering, key=lambda mount: len(mount["mountPath"])
                    )
                    self.assertFalse(scratch.get("readOnly", False))
                    self.assertIn("emptyDir", volumes[scratch["name"]])
                    (cache,) = [
                        mount
                        for mount in mounts
                        if mount["mountPath"] == "/models"
                    ]
                    self.assertTrue(cache["readOnly"])
        self.assertEqual(
            {"scope-model", "answer-model", "filtered-embedding"}, seen
        )

    def test_embedding_starts_with_a_legacy_read_only_model_store(self):
        rendered = self.render()
        self.assertEqual(0, rendered.returncode, rendered.stderr)
        (embedding,) = [
            doc
            for doc in kubernetes_yaml.objects(rendered.stdout)
            if doc["kind"] == "Deployment"
        ]
        (embed,) = embedding["spec"]["template"]["spec"]["containers"]
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cache = root / "cache"
        (cache / "blobs").mkdir(parents=True)
        (cache / "manifests").mkdir()
        (cache / "manifests/fixture").write_text("legacy\n")
        for path in (cache, cache / "blobs", cache / "manifests"):
            path.chmod(0o555)
            self.addCleanup(path.chmod, 0o755)

        scratch = root / "scratch"
        (root / "ollama").write_text(
            "#!/bin/sh\n"
            "set -eu\n"
            '[ "$1" = serve ]\n'
            'mkdir "$OLLAMA_MODELS/manifests-v2"\n'
            'cat "$OLLAMA_MODELS/manifests/fixture"\n'
        )
        (root / "ollama").chmod(0o700)
        env = {item["name"]: item["value"] for item in embed["env"]}
        script = embed["args"][0].replace(env["OLLAMA_MODELS"], str(scratch))
        script = script.replace("/models/blobs", str(cache / "blobs"))
        script = script.replace("/models/manifests", str(cache / "manifests"))
        result = subprocess.run(
            [*embed["command"], script],
            env={
                **os.environ,
                "PATH": f"{root}:{os.environ['PATH']}",
                "OLLAMA_MODELS": str(scratch),
            },
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("legacy\n", result.stdout)
        self.assertTrue((scratch / "manifests-v2").is_dir())
        self.assertFalse((cache / "manifests-v2").exists())
        self.assertEqual(cache / "blobs", (scratch / "blobs").resolve())
        self.assertEqual(
            cache / "manifests", (scratch / "manifests").resolve()
        )


class ModelTests(unittest.TestCase):
    def test_ai_concurrency_only_changes_expected_workload_environment(self):
        def render(capacity):
            result = helm(
                "--set",
                "refresh.slot=first",
                "--set-json",
                "aiConcurrency=" + json.dumps(capacity),
            )
            self.assertEqual(0, result.returncode, result.stderr)
            return {
                (obj["kind"], obj["metadata"]["name"]): obj
                for obj in kubernetes_yaml.objects(result.stdout)
                if obj is not None
            }

        default = render({})
        two_runners = {"OLLAMA_NUM_PARALLEL": "2"}
        for capacity, expected in (
            (
                {"max_inflight_turns": 2},
                {"conversation-api": {"SEARCH_API_TURN_SLOTS": "2"}},
            ),
            (
                {
                    "max_inflight_turns": 2,
                    "answer_slots": 2,
                    "answer_ollama_parallel": 2,
                },
                {
                    "conversation-api": {
                        "SEARCH_API_TURN_SLOTS": "2",
                        "SEARCH_API_ANSWER_SLOTS": "2",
                    },
                    "answer-model": two_runners,
                },
            ),
            (
                {
                    "max_inflight_turns": 4,
                    "scope_slots": 2,
                    "answer_slots": 2,
                    "scope_ollama_parallel": 2,
                    "answer_ollama_parallel": 2,
                },
                {
                    "conversation-api": {
                        "SEARCH_API_TURN_SLOTS": "4",
                        "SEARCH_API_SCOPE_SLOTS": "2",
                        "SEARCH_API_ANSWER_SLOTS": "2",
                    },
                    "scope-model": two_runners,
                    "answer-model": two_runners,
                },
            ),
        ):
            with self.subTest(capacity=capacity):
                changed = render(capacity)
                for role, env in expected.items():
                    spec = changed["Deployment", role]["spec"]["template"]
                    (container,) = spec["spec"]["containers"]
                    values = {
                        entry["name"]: entry["value"]
                        for entry in container["env"]
                    }
                    self.assertEqual(env, {name: values[name] for name in env})
                    take_back(container["env"], env)
                self.assertEqual(default, changed)

    def test_ai_concurrency_rejects_invalid_settings(self):
        for option in (
            "max_inflight_turns=0",
            "max_inflight_turns=5",
            "max_inflight_turns=1.5",
            "answer_slots=true",
            "answer_slots=2",
            "scope_slots=2",
            "scope_ollama_parallel=3",
            "answer_ollama_parallel=0",
            "unknown=1",
        ):
            with self.subTest(option=option):
                result = helm("--set", f"aiConcurrency.{option}")
                self.assertNotEqual(0, result.returncode)
                self.assertRegex(result.stderr, r"aiConcurrency|slot count")

    def test_scope_startup_and_readiness_require_pinned_serving_model(self):
        result = helm()
        self.assertEqual(0, result.returncode, result.stderr)
        deployment = next(
            item
            for item in kubernetes_yaml.objects(result.stdout)
            if item["kind"] == "Deployment"
            and item["metadata"]["name"] == "scope-model"
        )
        self.assertEqual(1, deployment["spec"]["replicas"])
        (container,) = deployment["spec"]["template"]["spec"]["containers"]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model, tag = SCOPE_MODEL.split(":")
            repository = f"manifests/registry.ollama.ai/library/{model}"
            manifests = root / repository
            manifests.mkdir(parents=True)
            pins = DEPLOY / "models/ollama" / model
            incumbent = "8b-instruct-2512-q4_K_M"
            base = (pins / f"{incumbent}.json").read_bytes()
            (manifests / incumbent).write_bytes(base)
            pinned = (pins / f"{tag}.json").read_bytes()
            base_list = (
                f"NAME    ID    SIZE    MODIFIED\n"
                f"{model}:{incumbent}    {sha256(base).hexdigest()[:12]}"
            )
            scope_list = (
                f"{base_list}\n{SCOPE_MODEL}    {SCOPE_MODEL_DIGEST[:12]}"
            )
            ollama = root / "ollama"
            ollama.write_text(
                '#!/bin/sh -e\ntest "$*" = list\n'
                'printf "%s\\n" "$OLLAMA_LIST"\n'
            )
            ollama.chmod(0o700)
            candidate = manifests / tag
            for name, manifest, listing, ready in (
                ("incumbent only", b"", base_list, False),
                ("wrong manifest digest", pinned + b"\n", scope_list, False),
                ("tag missing from serving list", pinned, base_list, False),
                (
                    "wrong digest in serving list",
                    pinned,
                    f"{base_list}\n{SCOPE_MODEL}    {'0' * 12}",
                    False,
                ),
                ("pinned tag and digest", pinned, scope_list, True),
            ):
                if manifest:
                    candidate.write_bytes(manifest)
                for probe in ("startupProbe", "readinessProbe"):
                    with self.subTest(probe=probe, cache=name):
                        check = subprocess.run(
                            container[probe]["exec"]["command"],
                            env={
                                **os.environ,
                                "OLLAMA_MODELS": tmp,
                                "OLLAMA_LIST": listing,
                                "PATH": f"{tmp}:{os.environ['PATH']}",
                            },
                            capture_output=True,
                            text=True,
                            timeout=5,
                            check=False,
                        )
                        self.assertEqual(
                            ready, check.returncode == 0, check.stderr
                        )
