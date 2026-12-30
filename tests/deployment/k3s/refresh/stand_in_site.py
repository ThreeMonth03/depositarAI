"""A site whose cluster, index and source of data stand in for real ones."""

import atexit
import copy
import gzip
import json
import shutil
import sqlite3
import subprocess
import sys
import time
import unittest
from contextlib import (
    closing,
    contextmanager,
    redirect_stdout,
)
from dataclasses import replace
from datetime import date, datetime, timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import DEFAULT, Mock, patch
from urllib.parse import urlsplit

from depositarai import eligibility
from depositarai.api.retrieval.index import load_binding
from depositarai.catalog import embedding, policy
from depositarai.catalog.build import identity
from depositarai.catalog.bundle import CatalogBundle
from depositarai.operations.catalog import (
    access,
    chunks,
    transport,
    writer,
)
from depositarai.operations.deployment.refresh import (
    candidate as refresh_candidate,
)
from depositarai.operations.deployment.refresh import (
    cluster as refresh_cluster,
)
from depositarai.operations.deployment.refresh import (
    difference,
    prepare,
    record,
    recovery,
    timing,
)
from depositarai.operations.deployment.refresh import export as refresh_export
from depositarai.operations.deployment.refresh import (
    preflight as refresh_preflight,
)
from depositarai.operations.deployment.refresh import previous as restore
from depositarai.operations.deployment.refresh import run as refresh
from depositarai.operations.deployment.refresh import status as refresh_status
from depositarai.operations.deployment.refresh import visibility as watchdog
from depositarai.operations.deployment.refresh.record import start_on
from depositarai.operations.metadata_sync import (
    storage,
    sync,
    visibility,
)
from depositarai.operations.shared import source_identity
from depositarai.transport.http import HTTPResponse, UrllibTransport
from tests.catalog.test_access import AccessClient
from tests.catalog.test_direct_writer import VECTOR, RecordingIndex
from tests.metadata_sync.fixtures import keyset_page
from tests.metadata_sync.sync_fixture import dataset
from tests.support.private_files import private_text

SERVICE_IP = "10.91.0.10"
POD_IP = "10.91.0.11"
SEED_POD_IP = "192.0.2.12"
REVISION = "1" * 40
KEY = "a" * 64
EMBEDDING_IMAGE = "ollama/ollama@sha256:" + "a" * 64
STARTED = start_on(date(2026, 12, 15))
EXTENT_A, EXTENT_B = [121, 25], [139.7, 35.6]
CAPACITY = {
    "free_cpu_m": 7500,
    "free_memory_mi": 7424,
    "scale_down_credit_cpu_m": 0,
    "scale_down_credit_memory_mi": 0,
    "free_gpu": 3,
    "pending_pods": 0,
    "cpu_reserve_m": 100,
    "additional_gpu": 1,
    "largest_cpu_surge": {"cpu_m": 2000, "memory_mi": 512},
    "required_cpu_m": 2100,
    "required_memory_mi": 512,
    "largest_memory_surge": {"cpu_m": 2000, "memory_mi": 512},
}

# Tests copy these sites, and never change them.
STARTING_SITES = {}


class RefreshFixture(unittest.TestCase):
    document_count = 8
    seed_producer = policy.recipe_source_identity(identity.RECIPE_VERSION)
    record_seed_embedding = True

    @classmethod
    def setUpClass(cls):
        """Take the starting catalog. One process builds each kind once."""
        kind = (
            cls.document_count,
            cls.seed_producer,
            cls.record_seed_embedding,
            cls.prepare_rows,
            cls.seed_vectors,
        )
        if kind not in STARTING_SITES:
            folder = TemporaryDirectory()
            atexit.register(folder.cleanup)
            STARTING_SITES[kind] = cls.starting_site(Path(folder.name))
        cls.seed_template = STARTING_SITES[kind]

    @classmethod
    def starting_site(cls, root):
        """Build the starting catalog before any failure is armed."""
        site = cls()
        site.root = root
        site.prepare_rows()
        site.build_seed()
        return site

    def prepare_rows(self):
        self.rows = [dataset(i) for i in range(1, self.document_count + 1)]
        self.extent(EXTENT_A)
        self.sync = sync.sync

    def build_seed(self):
        cache = self.root / "cache"
        cache.mkdir(mode=0o700)
        target = storage.CatalogTarget(
            cache,
            embedding_identity=chunks.embedding_identity({})
            if self.record_seed_embedding
            else None,
        )
        with patch.object(
            policy, "recipe_source_identity", return_value=self.seed_producer
        ):
            seed = self.sync_bundle(target)
        bundle = self.bundle
        self.seed = RecordingIndex(bundle)
        proof = writer.write_documents(
            lambda: self.seed,
            bundle,
            recipe="b" * 64,
            intent_root=self.root / "seed-intents",
            donor=lambda *_: None,
            embed=self.seed_vectors,
            limit=len(self.rows),
            deadline=time.monotonic() + 600,
        )
        self.seed.request("PUT", f"/{self.seed.index}/_block/write", None)
        self.seed.calls.clear()
        self.seed_path = Path(seed["bundle_path"]).relative_to(self.root)
        self.vector_digest = proof["vectors_sha256"]

    def copy_seed(self, template):
        # Keep the sealed files, locks and index private to this exercise.
        shutil.copytree(template.root, self.root, dirs_exist_ok=True)
        self.seed_path = template.seed_path
        self.vector_digest = template.vector_digest
        self.seed = copy.deepcopy(template.seed)
        # build_seed already verified this immutable snapshot. The refresh
        # still loads and verifies the private copy on disk.
        # Keep the bundle's lazy lookups private too.
        self.bundle = replace(template.bundle)

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.prepare_rows()
        self.copy_seed(self.seed_template)
        bundle = self.bundle
        key = private_text(self.root / "key", KEY)
        _, _, digest = EMBEDDING_IMAGE.partition("@")
        private_text(self.root / record.COMPARED, digest)
        self.cfg = {
            "root": str(self.root),
            "api_key": str(key),
            "admin_password": str(key),
            "ca": str(key),
            "kubeconfig": "fixture",
            "cache_claim": "fixture-cache",
            "files": {"per_night": 0},
            "embedding": {
                embedding.CATALOG_MANIFEST: embedding.MODEL_DIGEST,
                "services": {
                    "ollama-embedding": {
                        "image": EMBEDDING_IMAGE,
                        "environment": {},
                    }
                },
            },
            "seed": {
                "bundle_id": bundle.bundle_id,
                "bundle_path": str(self.root / self.seed_path),
                "manifest": bundle.manifest_sha256,
                "documents": len(self.rows),
                "revision": REVISION,
                "vectors_sha256": self.vector_digest,
            },
        }
        self.routed = "seed"
        self.cluster = refresh_cluster.Cluster(self.cfg, 0)
        self.cluster_call = self.cluster.call
        self.deploy_candidate = refresh_candidate.deploy
        self.manifests = {"seed": bundle.manifest_sha256}
        self.indexes = {self.seed.index: self.seed}
        self.standbys = {record.API: self.deployment("seed")}
        self.allocatable = {
            "cpu": "10",
            "memory": "8Gi",
            "nvidia.com/gpu": "5",
        }
        self.scale_error = None
        self.users = {}
        self.withdrawn = {}
        self.withdrawal_data = {}
        self.withdrawal_version = 1
        self.probes = []
        self.patches = []
        self.annotations = {}
        self.embedding_inputs = []
        self.delayed = None
        self.race = self.reject_routed = self.wrong_manifest = False
        self.block_candidate_writes = True
        self.wrong_candidate_manifest = False
        self.candidate_status = Mock(return_value=200)
        self.extent(EXTENT_B)
        self.use_patch(refresh, "Cluster", self.cluster_at_deadline)
        self.use_patch(refresh_preflight, "Cluster", self.cluster_at_deadline)
        self.use_patch(refresh_cluster, "Cluster", self.cluster_at_deadline)
        self.preflight_client = Mock()
        self.preflight_client.request.side_effect = self.index_read
        self.tls_check = self.use_patch(
            refresh_preflight,
            "check_refresh_tls",
            return_value=(
                self.preflight_client,
                {"status": "ready", "code": "ok", "findings": []},
            ),
        )
        self.use_patch(self.cluster, "call", self.kube_call)
        self.use_patch(
            self.cluster, "target", lambda r: self.target(r["slot"])
        )
        self.use_patch(self.cluster, "endpoints", self.endpoints)
        self.use_patch(refresh_candidate, "deploy", self.deploy)
        self.use_patch(
            source_identity,
            "require_clean_revision",
            return_value=REVISION,
        )
        self.clock = self.use_patch(refresh, "datetime")
        self.clock.now.side_effect = lambda _: self.wall
        self.clock.fromisoformat.side_effect = datetime.fromisoformat
        # Whole seconds keep sums and differences exact.
        self.tick = float(int(time.monotonic()))
        self.time = self.use_patch(refresh, "time", wraps=time)
        self.time.monotonic.side_effect = lambda: self.tick
        self.time.sleep.side_effect = self.advance
        for module in (
            refresh_cluster,
            timing,
            prepare,
            restore,
            recovery,
            refresh_preflight,
        ):
            self.use_patch(module, "time", self.time)
        for module in (prepare, timing):
            self.use_patch(module, "datetime", self.clock)
        self.use_patch(refresh_export, "time", self.time)
        self.use_patch(refresh_status, "time", self.time)
        self.use_patch(refresh_status, "datetime", self.clock)
        self.use_patch(
            refresh_status, "STATUS_FILE", self.root / "last-run.json"
        )
        self.use_patch(refresh_export, "datetime", self.clock)
        self.use_patch(difference, "datetime", self.clock)
        self.use_patch(difference.transport, "time", self.time)
        self.use_patch(sync, "sync", self.sync_bundle)
        self.use_patch(transport.ssl, "SSLContext")
        self.use_patch(
            transport.OpenSearchClient,
            "request",
            autospec=True,
            side_effect=self.opensearch,
        )
        self.use_patch(UrllibTransport, "send", self.send)
        self.use_patch(
            refresh_cluster, "read_routed_version", self.routed_version
        )

    def seed_vectors(self, inputs):
        return [VECTOR] * len(inputs)

    def index_read(self, method, path, payload=None):
        if not path.endswith(("/_mapping", "/_stats/store")):
            return self.indexes[path.split("/")[1]].request(
                method, path, payload
            )
        if path.endswith("/_mapping"):
            return 200, {}
        index = refresh_preflight.catalog_index_name(self.cfg["seed"])
        if (self.root / record.STATE).exists():
            index = refresh_preflight.catalog_index_name(
                self.state()["active"]
            )
        self.assertEqual((method, path), ("GET", f"/{index}/_stats/store"))
        store = {"size_in_bytes": 100_000_000}
        return 200, {
            "_shards": {"failed": 0},
            "indices": {index: {"primaries": {"store": store}}},
        }

    def cluster_at_deadline(self, _cfg, deadline):
        self.cluster.deadline = deadline
        return self.cluster

    def use_patch(self, target, name, new=DEFAULT, **options):
        return self.enterContext(patch.object(target, name, new, **options))

    def extent(self, coordinates):
        self.rows[0]["spatial"] = {"type": "Point", "coordinates": coordinates}

    def sync_bundle(self, *args, **kwargs):
        report = self.sync(
            *args,
            **kwargs,
            fetch=lambda after, limit, _: keyset_page(self.rows, after, limit),
        )
        self.bundle = CatalogBundle.load(
            Path(report["bundle_path"]),
            expected_manifest_sha256=report["manifest_sha256"],
        )
        return report

    def opensearch(
        self,
        client,
        method,
        path,
        payload=None,
        *,
        username=None,
        password=None,
        ndjson=False,
    ):
        client._prepare_request(
            method, path, payload, username, password, ndjson
        )
        if username is not None:
            return self.users[username].request(
                method, path, payload, username=username, password=password
            )
        if path.startswith(access.SECURITY_PATH):
            username = path.rsplit("/", 1)[1]
            index = "depositar-catalog." + username.rsplit("_", 1)[1]
            user = self.users.setdefault(
                username,
                AccessClient(len(self.bundle.documents), index=index),
            )
            return user.request(method, path, payload)
        index = path.split("/")[1]
        if method == "DELETE":
            self.assertEqual("/" + index, path)
            self.assertNotEqual(self.seed.index, index)
            return (200 if self.indexes.pop(index, None) else 404), {}
        if index not in self.indexes:
            if method == "GET" and path == "/" + index:
                return 404, {}
            self.assertEqual(client._build_index, index)
            candidate = RecordingIndex(self.bundle)
            candidate.index = index
            candidate.persist_block = self.block_candidate_writes
            self.indexes[index] = candidate
        return self.indexes[index].request(
            method, path, payload, ndjson=ndjson
        )

    def kube_call(self, verb, kind, *args, **options):
        if kind == "configmap" and args[0] == "eligibility-fixture":
            return self.withdrawal_map(verb, options.get("body", []))
        if verb == "rollout":
            self.assertEqual("status", kind)
            self.assertNotEqual(
                "deployment/" + record.api_name(self.routed), args[0]
            )
            return None
        if kind == "nodes":
            self.assertEqual("get", verb)
            return {
                "items": [
                    {
                        "metadata": {"name": "fixture-node"},
                        "status": {"allocatable": self.allocatable},
                    }
                ]
            }
        if kind == "deployments":
            self.assertEqual("get", verb)
            return {"items": list(self.standbys.values())}
        if kind in {"deployment", "pods", "configmap", "secret"}:
            return self.workload_call(verb, kind, *args)
        self.assertEqual("service", kind)
        if verb == "get":
            return {
                "metadata": {
                    "uid": "fixture",
                    "resourceVersion": str(len(self.patches)),
                    "annotations": self.annotations,
                },
                "spec": {
                    "selector": {record.SLOT: self.routed},
                    "clusterIP": SERVICE_IP,
                },
            }
        return self.patch_route(args)

    @property
    def replicas(self):
        return {
            row["spec"]["selector"]["matchLabels"][record.SLOT]: row["spec"][
                "replicas"
            ]
            for row in self.standbys.values()
        }

    def workload_call(self, verb, kind, *args):
        if verb in {"patch", "delete"}:
            return self.change_standby(verb, kind, *args)
        self.assertEqual("get", verb)
        if kind == "pods":
            if args[0] == "--all-namespaces":
                return {"items": self.capacity_pods()}
            slot = args[1].removeprefix(record.SLOT + "=")
            return {"items": self.standby_pods(record.api_name(slot))}
        if args[0] == "filtered-embedding":
            return self.deployment("seed")
        if "--ignore-not-found" in args:
            return self.standbys.get(args[0])
        return json.loads(json.dumps(self.standbys[args[0]]))

    def withdrawal_map(self, verb, patch):
        listed = eligibility.encode(self.withdrawal_version, self.withdrawn)
        config = {
            "metadata": {
                "name": "eligibility-fixture",
                "uid": "fixture",
                "resourceVersion": str(self.withdrawal_version),
            },
            "data": {
                **self.withdrawal_data,
                eligibility.FILE_NAME: listed.decode(),
            },
        }
        if verb == "get":
            return config
        self.assertEqual("patch", verb)
        for change in patch:
            _, section, key = change["path"].split("/")
            if change["op"] == "test":
                self.assertEqual(config[section][key], change["value"])
            else:
                config[section][key] = change["value"]
        data = config["data"]
        saved = eligibility.parse(data.pop(eligibility.FILE_NAME).encode())
        self.withdrawn = {k: dict(v) for k, v in saved.datasets.items()}
        self.withdrawal_version = saved.version
        self.withdrawal_data = data
        return config

    def target(self, slot):
        self.assertEqual(1, self.replicas[slot])
        return slot, SEED_POD_IP if slot == "seed" else POD_IP

    def endpoints(self, service):
        if service == record.API:
            return [self.target(self.routed)]
        return [("fixture-backend", POD_IP)]

    def deployment(self, slot):
        selector = {record.SLOT: slot}
        pod = {
            "metadata": {"labels": selector.copy()},
            "spec": {
                "containers": [
                    {
                        "name": "api",
                        "image": EMBEDDING_IMAGE,
                        "env": [],
                        "volumeMounts": [
                            {
                                "name": "eligibility",
                                "mountPath": str(eligibility.CONTAINER_ROOT),
                                "readOnly": True,
                            }
                        ],
                        "resources": {
                            "requests": {
                                "cpu": "2",
                                "memory": "512Mi",
                                "nvidia.com/gpu": "1",
                            }
                        },
                    }
                ],
                "volumes": [
                    {
                        "name": "catalog-bundle",
                        "persistentVolumeClaim": {},
                    },
                    {"name": "query-binding", "configMap": {}},
                    {"name": "query-credentials", "secret": {}},
                    {
                        "name": "eligibility",
                        "configMap": {"name": "eligibility-fixture"},
                    },
                ],
            },
        }
        return {
            "metadata": {
                "name": record.api_name(slot),
                "uid": f"fixture-{slot}",
                "resourceVersion": "1",
            },
            "spec": {
                "replicas": 1,
                "selector": {"matchLabels": selector},
                "template": pod,
            },
        }

    def patch_route(self, args):
        uid, version, old, new, annotations = json.loads(args[3])
        self.assertEqual("fixture", uid["value"])
        self.assertEqual(str(len(self.patches)), version["value"])
        self.assertEqual(self.routed, old["value"])
        self.assertEqual(1, self.replicas[new["value"]])
        if new["value"] != "seed" and not self.patches:
            self.assertGreaterEqual(
                self.wall, self.start(self.wall) + timing.PROMOTE_AFTER
            )
        if self.race and self.delayed is None:
            self.delayed = new["value"]
            raise subprocess.TimeoutExpired("forward patch", 0)
        if self.race and not self.patches:
            # Forward commits between recovery's GET and its first PATCH.
            self.routed = self.delayed
            self.patches.append(self.routed)
            raise subprocess.CalledProcessError(1, "resourceVersion test")
        self.routed = new["value"]
        self.annotations = annotations["value"]
        self.patches.append(self.routed)

    def standby_pods(self, deployment):
        row = self.standbys.get(deployment)
        if row is None:
            return []
        spec = row["spec"]
        pod = {**spec["template"], "status": {"phase": "Running"}}
        return [pod] * spec["replicas"]

    def capacity_pods(self):
        pods = [
            {
                "metadata": {
                    **pod["metadata"],
                    "namespace": record.NAMESPACE,
                },
                "spec": {**pod["spec"], "nodeName": "fixture-node"},
                "status": pod["status"],
            }
            for deployment in self.standbys
            for pod in self.standby_pods(deployment)
        ]
        pods.append(
            {
                "metadata": {"namespace": "fixture-other-namespace"},
                "spec": {
                    "nodeName": "fixture-node",
                    "containers": [
                        {
                            "name": "other",
                            "resources": {
                                "requests": {
                                    "cpu": "500m",
                                    "memory": "256Mi",
                                    "nvidia.com/gpu": "1",
                                }
                            },
                        }
                    ],
                },
                "status": {"phase": "Running"},
            }
        )
        return pods

    def change_standby(self, verb, kind, deployment, *args):
        if verb == "delete":
            self.assertNotEqual(record.api_name(self.routed), deployment)
            if kind == "deployment":
                self.standbys.pop(deployment, None)
            else:
                self.assertIn("--wait=false", args)
            return
        self.assertEqual("deployment", kind)
        patch = json.loads(args[-1])
        row = self.standbys[deployment]
        meta = row["metadata"]
        if meta["resourceVersion"] != patch[1]["value"]:
            raise subprocess.CalledProcessError(1, "stale patch")
        self.assertEqual(row["metadata"]["uid"], patch[0]["value"])
        slot = row["spec"]["selector"]["matchLabels"][record.SLOT]
        self.assertEqual(slot, patch[2]["value"])
        replicas = patch[3]["value"]
        self.assertEqual(
            {"op": "replace", "path": "/spec/replicas", "value": replicas},
            patch[3],
        )
        if replicas == 0:
            self.assertNotEqual(self.routed, slot)
        else:
            self.assertEqual(1, replicas)
            self.assertEqual(0, row["spec"]["replicas"])
        if self.scale_error:
            raise self.scale_error
        if replicas == row["spec"]["replicas"]:
            self.assertEqual("/metadata/annotations", patch[4]["path"])
        row["spec"]["replicas"] = replicas
        meta["resourceVersion"] = str(int(meta["resourceVersion"]) + 1)

    def deploy(
        self, _cluster, _claim, active, candidate, binding, _password, *, spec
    ):
        path = self.root / candidate["slot"] / access.BINDING_NAME
        self.assertEqual(binding, load_binding(path, self.bundle))
        release = active if self.wrong_candidate_manifest else candidate
        self.manifests[candidate["slot"]] = release["manifest"]
        slot = candidate["slot"]
        self.standbys[record.api_name(slot)] = self.deployment(slot)
        self.standbys[record.api_name(slot)]["spec"] = spec

    def create_candidate(self, row, budget):
        row["metadata"]["uid"] = "fixture-candidate"
        row["metadata"]["resourceVersion"] = "1"
        self.standbys[row["metadata"]["name"]] = row
        candidate = self.state()["pending"]
        self.deployed_candidate = candidate
        self.manifests[candidate["slot"]] = candidate["manifest"]
        if budget is not None:
            prepare_end = self.start(self.wall) + timing.PREPARE_BUDGET
            self.advance((prepare_end - self.wall).total_seconds() - budget)

    def use_candidate_rollout(self, *, ready_after, budget=None):
        self.use_patch(refresh_candidate, "deploy", self.deploy_candidate)
        self.use_patch(self.cluster, "call", self.cluster_call)

        def run(command, *, input, timeout, **_):
            verb, *args = command[5:]
            value = {}
            if verb == "create" and json.loads(input)["kind"] == "Deployment":
                self.create_candidate(json.loads(input), budget)
            if verb == "rollout":
                wait = int(
                    args[-1].removeprefix("--timeout=").removesuffix("s")
                )
                elapsed = min(ready_after, wait, timeout)
                self.advance(elapsed)
                if ready_after > elapsed:
                    raise subprocess.CalledProcessError(
                        1, command, stderr=b"fixture rollout error"
                    )
            elif verb == "patch" and input is not None:
                value = self.kube_call(verb, *args, body=json.loads(input))
            elif verb != "create":
                value = self.kube_call(verb, *args)
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=b"" if value is None else json.dumps(value).encode(),
            )

        process = SimpleNamespace(**vars(subprocess))
        self.use_patch(refresh_cluster, "subprocess", process)
        return self.use_patch(process, "run", side_effect=run)

    def send(self, request, *, timeout, **_):
        url = urlsplit(request.url)
        peer, path = url.hostname, url.path
        if path == "/api/tags":
            models = [
                {
                    "name": embedding.MODEL,
                    "digest": embedding.catalog_manifest(
                        self.cfg["embedding"]
                    ),
                }
            ]
            return HTTPResponse(
                200, (), json.dumps({"models": models}).encode(), request.url
            )
        if path == "/api/embed":
            payload = json.loads(request.body)
            self.embedding_inputs.extend(payload["input"])
            data = {
                "model": embedding.MODEL,
                "embeddings": [VECTOR] * len(payload["input"]),
            }
            return HTTPResponse(
                200, (), json.dumps(data).encode(), request.url
            )
        self.assertEqual(
            "Bearer " + KEY, dict(request.headers)["Authorization"]
        )
        slot = self.serving_slot(peer)
        self.probes.append((peer, slot, path))
        if path == "/readyz":
            if peer == POD_IP:
                status = self.candidate_status(timeout)
                if status != 200:
                    return HTTPResponse(status, (), b"{}", request.url)
            if self.reject_routed and peer == SERVICE_IP and slot != "seed":
                self.cluster.deadline = time.monotonic()
                return HTTPResponse(503, (), b"{}", request.url)
            data = {
                "ready": True,
                "reranker_ready": True,
                "documents": (
                    self.cfg["seed"]["documents"]
                    if slot == "seed"
                    else len(self.bundle.documents)
                ),
            }
        else:
            self.assertEqual("/v1/version", path)
            data = self.version_fixture(slot)
        return HTTPResponse(200, (), json.dumps(data).encode(), request.url)

    def serving_slot(self, peer):
        return {
            SERVICE_IP: self.routed,
            SEED_POD_IP: "seed",
            POD_IP: next(reversed(self.manifests)),
        }[peer]

    def version_fixture(self, slot):
        return {
            "revision": REVISION,
            "catalog_manifest_sha256": self.manifests[slot],
        }

    def routed_version(self, peer, key, timeout):
        self.assertEqual(SERVICE_IP, peer)
        self.assertEqual(KEY, key)
        self.assertGreater(timeout, 0)
        self.assertLessEqual(timeout, 30)
        slot = self.routed
        self.probes.append((peer, slot, "/v1/version"))
        if self.wrong_manifest and slot != "seed":
            self.cluster.deadline = time.monotonic()
            return self.version_fixture("seed")
        return self.version_fixture(slot)

    @contextmanager
    def no_api_start(self):
        """Let the wait for the API fail, after it had its whole time."""
        left = []

        def time_out(cluster, _release):
            left.append(cluster.deadline - self.tick)
            raise TimeoutError

        with patch.object(recovery, "wait_for_api", time_out):
            yield
        [seconds] = left
        self.assertGreaterEqual(seconds, recovery.API_ROLLOUT_SECONDS)

    def advance(self, seconds):
        self.tick += seconds
        self.wall += timedelta(seconds=seconds)

    def start(self, day):
        return start_on(day, timing.start_time(self.cfg))

    def set_window(self, day=15, minute=0):
        self.wall = self.start(STARTED.replace(day=day)) + timedelta(
            minutes=minute
        )

    def run_window(self, day=15, minute=0, *, rollback=False):
        self.set_window(day, minute)
        return refresh.run(self.cfg, rollback=rollback)

    def run_scheduled(self, expected_code, expected_status):
        """Run the command that the schedule runs, and return its report."""
        code, result = self.run_cli("--record-scheduled-result")
        self.assertEqual(
            (expected_code, expected_status), (code, result["status"])
        )
        return result

    def assert_no_journal_or_switch(self):
        self.assertFalse((self.root / record.STATE).exists())
        self.assertFalse(self.patches)

    def run_cli(self, *args, client=b"token:opaque"):
        path = self.root / "config.json"
        path.write_text(json.dumps(self.cfg))
        output = StringIO()
        run = refresh_cluster.subprocess.run

        def kubectl(command, **options):
            if command[5:7] == ["config", "view"]:
                return SimpleNamespace(stdout=client)
            return run(command, **options)

        with (
            patch.object(sys, "argv", ["k3s-refresh", str(path), *args]),
            patch.object(
                refresh_cluster.subprocess,
                "run",
                side_effect=kubectl,
            ),
            patch.object(
                refresh_status,
                "STATUS_FILE",
                self.root / "last-run.json",
            ),
            redirect_stdout(output),
        ):
            code = refresh.main()
        return code, json.loads(output.getvalue())

    def state(self):
        return json.loads((self.root / record.STATE).read_bytes())

    def downloaded(self, *, during_write=False):
        """Return the datasets of the file that visitors can download."""
        path = refresh_export.offered(self.root)
        self.assertEqual(
            {path.name, "made-from"},
            {row.name for row in path.parent.iterdir()},
        )
        if not during_write:
            self.assertFalse((self.root / "catalog.sqlite").exists())
        with (
            closing(sqlite3.connect(":memory:")) as file,
            gzip.open(path) as packed,
        ):
            file.deserialize(packed.read())
            return {row for (row,) in file.execute("SELECT id FROM datasets")}

    def check_public(self):
        names = {row["name"] for row in self.rows}

        with (
            patch.object(watchdog, "time", self.time),
            patch.object(watchdog.withdrawals, "time", self.time),
            patch.object(visibility, "public_names", return_value=names),
            patch.object(visibility, "dataset_state", return_value="public"),
        ):
            return watchdog.run(self.cfg, watchdog.CHECK)

    def assert_rolled_back(self):
        state = self.state()
        self.assertEqual("seed", state["active"]["slot"])
        self.assertNotIn("pending", state)
        self.assertEqual((SERVICE_IP, "seed", "/readyz"), self.probes[-1])
