"""Offline cutover regressions for the daily k3s refresh."""

import copy
import gzip
import hashlib
import json
import math
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import unittest
from contextlib import (
    closing,
    contextmanager,
    redirect_stderr,
    redirect_stdout,
)
from dataclasses import replace
from datetime import date, datetime, timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import DEFAULT, Mock, call, patch
from urllib.parse import parse_qs, urlsplit

from depositarai import eligibility, private_io
from depositarai.api.conversation.overview import evidence
from depositarai.api.retrieval import index
from depositarai.api.retrieval.index import load_binding
from depositarai.api.shared.catalog import (
    catalog_display_metadata,
    withdrawals,
)
from depositarai.api.shared.config import Settings
from depositarai.catalog import embedding, policy
from depositarai.catalog.build import identity
from depositarai.catalog.build.policy import MAX_LINE_BYTES
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.index_name import scoped_query_user
from depositarai.operations.catalog import (
    access,
    build_index,
    build_inputs,
    chunks,
    reuse,
    transport,
    verify_projection,
    writer,
)
from depositarai.operations.catalog import errors as catalog_errors
from depositarai.operations.deployment import certificate_check
from depositarai.operations.deployment.install import nightly
from depositarai.operations.deployment.install import (
    recovery as install_recovery,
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
    reader,
    record,
    recovery,
    retirement,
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
from depositarai.operations.deployment.release import capacity, preflight
from depositarai.operations.metadata_sync import (
    ckan,
    scan_pair,
    storage,
    sync,
    visibility,
)
from depositarai.operations.shared import openssl, source_identity
from depositarai.serialization import canonical_json
from depositarai.transport.http import HTTPResponse, UrllibTransport
from tests.catalog.test_access import AccessClient
from tests.catalog.test_direct_writer import VECTOR, RecordingIndex
from tests.metadata_sync.fixtures import keyset_page
from tests.metadata_sync.sync_fixture import dataset
from tests.support.catalog_export import saved_contents
from tests.support.handbook import refresh_options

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


class RefreshFixture(unittest.TestCase):
    document_count = 8
    seed_producer = policy.recipe_source_identity(identity.RECIPE_VERSION)
    record_seed_embedding = True

    seed_template = None

    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(cls.shared_seed())

    @classmethod
    @contextmanager
    def shared_seed(cls):
        """Build the starting catalog once, before any failure is armed."""
        with TemporaryDirectory() as directory:
            site = cls()
            site.root = Path(directory)
            site.prepare_rows()
            site.build_seed()
            cls.seed_template = site
            try:
                yield
            finally:
                cls.seed_template = None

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
        if self.seed_template is None:
            self.build_seed()
        else:
            self.copy_seed(self.seed_template)
        bundle = self.bundle
        key = self.root / "key"
        key.write_text(KEY)
        key.chmod(0o600)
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
                "deployment/" + record.name(self.routed), args[0]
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
            return {"items": self.standby_pods(record.name(slot))}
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
                "name": record.name(slot),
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
                self.wall, start_on(self.wall) + timing.PROMOTE_AFTER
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
            self.assertNotEqual(record.name(self.routed), deployment)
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
        self.standbys[record.name(slot)] = self.deployment(slot)
        self.standbys[record.name(slot)]["spec"] = spec

    def create_candidate(self, row, budget):
        row["metadata"]["uid"] = "fixture-candidate"
        row["metadata"]["resourceVersion"] = "1"
        self.standbys[row["metadata"]["name"]] = row
        candidate = self.state()["pending"]
        self.deployed_candidate = candidate
        self.manifests[candidate["slot"]] = candidate["manifest"]
        if budget is not None:
            prepare_end = start_on(self.wall) + timing.PREPARE_BUDGET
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

    def set_window(self, day=15, minute=0):
        self.wall = STARTED.replace(day=day) + timedelta(minutes=minute)

    def run_window(self, day=15, minute=0, *, rollback=False):
        self.set_window(day, minute)
        return refresh.run(self.cfg, rollback=rollback)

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


class VectorSwitchTests(RefreshFixture):
    document_count = 2

    def axes(self, inputs, *, swapped):
        vectors = []
        for text in inputs:
            vector = [0.0] * embedding.DIMENSIONS
            first = text.startswith("title: Dataset 1 |")
            vector[int(first == swapped)] = 1.0
            vectors.append(vector)
        return vectors

    def seed_vectors(self, inputs):
        return self.axes(inputs, swapped=False)

    def send(self, request, *, timeout, **options):
        if not request.url.endswith("/api/embed"):
            return super().send(request, timeout=timeout, **options)
        texts = json.loads(request.body)["input"]
        self.embedding_inputs.extend(texts)
        data = {
            "model": embedding.MODEL,
            "embeddings": self.axes(texts, swapped=True),
        }
        return HTTPResponse(200, (), json.dumps(data).encode(), request.url)

    def search(self, *, swapped):
        active = self.state()["active"]
        self.assertEqual(self.routed, active["slot"])
        bundle = CatalogBundle.load(
            Path(active["bundle_path"]),
            expected_manifest_sha256=active["manifest"],
        )
        store = self.indexes[refresh_preflight.catalog_index_name(active)]
        binding = self.root / self.routed / access.BINDING_NAME
        if self.routed == "seed":
            binding.parent.mkdir(exist_ok=True)
            binding.write_text(
                json.dumps(access._binding(bundle, store.index))
            )
            binding.chmod(0o600)
        client = index.IndexClient.__new__(index.IndexClient)
        client.binding = load_binding(binding, bundle)
        client.bundle, client.excluded = bundle, set()
        client.embedding_transport = object()

        def model(_transport, url, payload=None):
            if url.endswith("/api/tags"):
                return {
                    "models": [
                        {
                            "name": embedding.MODEL,
                            "digest": embedding.MODEL_DIGEST,
                        }
                    ]
                }
            self.assertEqual(
                [embedding.QUERY_PREFIX + "water"], payload["input"]
            )
            vector = [0.0] * embedding.DIMENSIONS
            vector[int(swapped)] = 1.0
            return {"model": embedding.MODEL, "embeddings": [vector]}

        with (
            patch.object(
                index, "service_address", return_value="http://embedding.test"
            ),
            patch.object(client, "json_request", model),
            patch.object(
                client, "_search", lambda body: self.hits(store, body)
            ),
        ):
            (vector,) = client.embed(["water"])
            return client.retrieve("water", {}, "vector", vector)

    def hits(self, store, body):
        nested = body["query"]["bool"]["must"][0]["nested"]
        query = nested["query"]["knn"][index.filters.VECTOR_FIELD]["vector"]
        hits = []
        for key, doc in store.documents.items():
            vector = doc["content_chunk_vector"][0]["vector"]
            score = sum(a * b for a, b in zip(vector, query, strict=True))
            score /= math.hypot(*vector) * math.hypot(*query)
            source = {field: doc[field] for field in body["_source"]}
            hits.append({**store.row(key), "_score": score, "_source": source})
        hits.sort(key=lambda hit: hit["_score"], reverse=True)
        return {
            "timed_out": False,
            "_shards": {"total": 1, "successful": 1, "failed": 0},
            "hits": {
                "hits": hits,
                "total": {"value": len(hits), "relation": "eq"},
            },
        }

    def test_swapped_axes_keep_scores_through_promotion_and_return(self):
        for row in self.rows:
            row["notes"] = "Revised description"
        result = self.run_window()
        self.assertEqual("refreshed", result["status"])
        self.assertEqual(0, result["reused_documents"])
        first, second = (row["id"] for row in self.rows)
        expected = [(first, 1.0), (second, 0.0)]
        self.assertEqual(expected, self.search(swapped=True))
        self.assertEqual(
            [(second, 1.0), (first, 0.0)], self.search(swapped=False)
        )
        code, report = self.run_cli("--use-previous")
        self.assertEqual((0, "restored"), (code, report["status"]))
        self.assertEqual(expected, self.search(swapped=False))


class PreviousCatalogTests(RefreshFixture):
    def setUp(self):
        super().setUp()
        self.set_window()
        self.assertEqual(0, self.run_cli()[0])
        self.before = self.state()
        self.current = self.routed
        self.patches.clear()

    def leave(self):
        return self.run_cli("--use-previous")

    def assert_unchanged(self):
        self.assertEqual(self.current, self.routed)
        expected = {
            **self.before,
            "catalog_switch": {
                "slot": self.current,
                "id": self.annotations[record.SWITCH],
                "day": self.before["day"],
                "pending": False,
            },
        }
        self.assertEqual(expected, self.state())

    def test_restored_catalog_survives_retry_and_next_night(self):
        code, report = self.leave()
        self.assertEqual(0, code)
        self.assertEqual("restored", report["status"])
        self.assertEqual("seed", self.routed)
        restored = self.state()
        self.assertEqual(self.before["previous"], restored["active"])
        self.assertEqual(self.before["active"], restored["previous"])
        self.assertNotIn("pending", restored)
        self.assertTrue(
            (self.root / "cache/download/made-from")
            .read_text()
            .startswith(self.cfg["seed"]["bundle_id"])
        )
        self.assertEqual(0, self.leave()[0])
        self.assertEqual(["seed"], self.patches)
        self.set_window(day=16)
        code, report = self.run_cli("--record-scheduled-result")
        self.assertEqual((1, "paused"), (code, report["status"]))
        self.assertIn("next_step", report)
        self.assertEqual(restored, self.state())
        self.assertEqual(["seed"], self.patches)
        self.assertEqual("refresh_failed", self.refresh_alarm())

    def refresh_alarm(self):
        with (
            patch.object(
                refresh_status,
                "STATUS_FILE",
                self.root / "last-run.json",
            ),
        ):
            return refresh_status.check()

    def test_manual_refresh_after_correction_releases_the_hold(self):
        self.assertEqual(0, self.leave()[0])
        self.set_window(day=16)
        self.extent(EXTENT_A)
        self.assertEqual("unchanged", self.run_cli()[1]["status"])
        self.set_window(day=17)
        self.assertEqual("unchanged", self.run_cli("--scheduled")[1]["status"])
        self.assertEqual("seed", self.routed)

    def test_return_after_correction_cannot_restore_rejected(self):
        self.assertEqual(0, self.leave()[0])
        self.set_window(day=16)
        self.extent(EXTENT_A)
        self.assertEqual("unchanged", self.run_cli()[1]["status"])
        self.assertEqual("no_previous_catalog", self.leave()[1].get("reason"))
        self.assertEqual("seed", self.routed)

    def test_resume_by_day_keeps_the_rejection(self):
        self.assertEqual(0, self.leave()[0])
        self.set_window(day=16, minute=60)
        for _ in range(2):
            self.assertEqual(0, self.run_cli("--resume")[0])
        self.set_window(day=17)
        self.assertEqual(
            "catalog_rejected", self.run_cli("--scheduled")[1]["reason"]
        )
        self.assertEqual("seed", self.routed)

    def test_a_hold_for_another_slot_does_not_stop_refresh(self):
        self.assertEqual(0, self.leave()[0])
        state = self.state()
        state["active"]["slot"] = "a" * 16
        self.routed = state["active"]["slot"]
        (self.root / record.STATE).write_text(json.dumps(state))
        self.set_window(day=16)
        with (
            patch.object(
                refresh, "refresh_once", return_value={"status": "unchanged"}
            ),
            patch.object(refresh_export, "write"),
            patch.object(self.cluster, "verify_route"),
        ):
            self.assertEqual(
                "unchanged", self.run_cli("--scheduled")[1]["status"]
            )
            self.assertEqual("no_previous_catalog", self.leave()[1]["reason"])

    def test_resume_interrupted_after_the_write(self):
        self.assertEqual(0, self.leave()[0])
        save = private_io.write_json

        def interrupted(*args, **kwargs):
            save(*args, **kwargs)
            raise KeyboardInterrupt

        with patch.object(private_io, "write_json", interrupted):
            with self.assertRaises(KeyboardInterrupt):
                self.run_cli("--resume")
        self.assertEqual("resumed", self.run_cli("--resume")[1]["status"])
        self.assertEqual("no_previous_catalog", self.leave()[1]["reason"])

    def test_return_repairs_a_journal_with_reversed_slots(self):
        self.assertEqual(0, self.leave()[0])
        state = self.state()
        state.update(active=state["previous"], previous=state["active"])
        self.routed = self.current
        (self.root / record.STATE).write_text(json.dumps(state))
        self.assertEqual("restored", self.leave()[1]["status"])
        self.assertEqual("seed", self.routed)

    def test_return_without_a_journal(self):
        (self.root / record.STATE).unlink()
        code, result = self.leave()
        self.assertEqual(1, code)
        self.assertEqual("k3s_refresh_journal_missing", result["error_code"])
        self.assertIn("refresh.json", result["next_step"])
        self.cfg.pop("embedding")
        self.assertEqual("refresh_disabled", self.leave()[1]["reason"])

    def test_manual_retry_cannot_republish_the_rejected_bundle(self):
        self.assertEqual(0, self.leave()[0])
        self.set_window(day=16)
        code, result = self.run_cli()
        self.assertEqual((1, "paused"), (code, result["status"]))
        self.assertEqual("seed", self.routed)
        self.assertEqual(["seed"], self.patches)
        self.assertEqual(0, self.leave()[0])
        self.assertEqual("seed", self.routed)

    def test_failed_candidate_is_not_a_previous_catalog(self):
        self.candidate_status.side_effect = [200, 503]
        self.extent(EXTENT_A)
        self.set_window(day=16)
        self.assertEqual(1, self.run_cli()[0])
        self.before = self.state()
        self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual([], self.patches)

    def test_missing_bundle_or_changed_service_refuses_the_switch(self):
        with patch.object(self.cluster, "service", side_effect=ValueError):
            self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        bundle = Path(self.before["previous"]["bundle_path"])
        bundle.rename(bundle.with_name("missing"))
        self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual([], self.patches)

    def test_delayed_switch_between_pending_and_committed_journals(self):
        # Lose the reply and stop before the usual cleanup can run.
        self.race = True
        with (
            patch.object(recovery, "recover", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.leave()
        pending = self.state()
        previous = pending["pending"]
        self.assertEqual(self.before["previous"], previous)
        self.assertEqual(self.current, self.routed)
        self.assertEqual(previous["slot"], self.delayed)

        # The queued patch lands between recovery's read and its first patch.
        self.assertEqual(0, self.run_cli("--rollback")[0])
        self.assertEqual([previous["slot"], self.current], self.patches)
        self.assert_unchanged()
        self.cluster.verify_route(
            self.before["active"], pending["service_uid"]
        )
        eligible = record.rollback_catalog(self.state())
        self.assertEqual(
            self.seed.index, refresh_preflight.catalog_index_name(eligible)
        )

        self.race = False
        self.assertEqual("restored", self.leave()[1]["status"])
        committed = self.state()
        self.assertEqual(previous, committed["active"])
        self.cluster.verify_route(previous, pending["service_uid"])
        self.assertEqual(self.before["active"], committed["previous"])
        rejected = committed["previous"]["bundle_id"]
        self.assertTrue(record.rejected(committed, rejected))
        self.assertIsNone(record.rollback_catalog(committed))
        self.assertEqual("resumed", self.run_cli("--resume")[1]["status"])
        self.assertTrue(record.rejected(self.state(), rejected))
        self.assertEqual("no_previous_catalog", self.leave()[1]["reason"])
        self.assertEqual(previous["slot"], self.routed)

    def test_interrupted_return_is_recoverable_with_rollback(self):
        self.standbys[record.API]["spec"]["replicas"] = 0
        with (
            patch.object(recovery, "recover", side_effect=InterruptedError),
            patch.object(
                self.cluster, "switch", side_effect=self.switch_then_lose_reply
            ),
        ):
            self.assertEqual(1, self.leave()[0])
        self.assertEqual("seed", self.routed)
        self.assertIn("pending", self.state())
        self.assertEqual(1, self.leave()[0])
        self.assertEqual(0, self.run_cli("--rollback")[0])
        self.assert_unchanged()
        self.assertEqual(0, self.replicas["seed"])
        self.assertEqual(0, self.leave()[0])

    def switch_then_lose_reply(self, *args, **kwargs):
        type(self.cluster).switch(self.cluster, *args, **kwargs)
        raise TimeoutError

    def test_cold_start_failure_returns_the_standby_to_zero(self):
        self.standbys[record.API]["spec"]["replicas"] = 0
        with self.no_api_start():
            self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual(0, self.replicas["seed"])
        self.assertEqual([], self.patches)

    def test_late_start_cannot_wake_the_standby_after_a_timeout(self):
        self.standbys[record.API]["spec"]["replicas"] = 0
        delayed = []

        def lose_start(verb, kind, *args, **options):
            if verb == "patch" and kind == "deployment" and not delayed:
                delayed.append((verb, kind, *args))
                raise subprocess.TimeoutExpired("start", 5)
            return self.kube_call(verb, kind, *args, **options)

        with patch.object(self.cluster, "call", lose_start):
            self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        with self.assertRaises(subprocess.CalledProcessError):
            self.kube_call(*delayed[0])
        self.assertEqual(0, self.replicas["seed"])

    def test_failure_after_pending_replace_leaves_the_original_record(self):
        original = private_io.write_json

        def lose_reply(fd, name, value, **options):
            original(fd, name, value, **options)
            if name == record.STATE and "pending" in value:
                raise OSError

        with patch.object(private_io, "write_json", lose_reply):
            self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual([], self.patches)

    def test_busy_lock_does_not_start_a_return(self):
        with private_io.locked_directory(self.root):
            self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual([], self.patches)

    def test_return_to_a_generation_survives_release_preflight(self):
        self.standbys[record.API]["spec"]["replicas"] = 0
        self.extent(EXTENT_A)
        self.assertEqual("refreshed", self.run_window(day=16)["status"])
        old = self.standbys[record.name(self.current)]
        old["spec"]["replicas"] = 0
        self.manifests.pop(self.current)
        self.manifests[self.current] = self.before["active"]["manifest"]
        self.assertEqual(0, self.leave()[0])
        self.assertEqual(self.current, self.routed)
        self.assertEqual(self.before["active"], self.state()["active"])
        self.assertEqual(
            self.current, preflight._active_refresh_slot(self.root)
        )

    def test_mismatched_standby_revision_refuses_before_startup(self):
        self.before["previous"]["revision"] = "2" * 40
        (self.root / record.STATE).write_bytes(canonical_json(self.before))
        self.standbys[record.API]["spec"]["replicas"] = 0
        with redirect_stderr(StringIO()) as err:
            code, result = self.leave()
        self.assertEqual(1, code)
        self.assertEqual("failed", result["status"])
        self.assertEqual("previous_release", result["reason"])
        self.assertNotIn("stage", result)
        self.assertIn("previous release", err.getvalue())
        self.assertNotIn("pending", err.getvalue())
        self.assert_unchanged()
        self.assertEqual(0, self.replicas["seed"])
        self.assertEqual([], self.patches)

    def test_stale_withdrawal_list_cannot_reintroduce_a_dataset(self):
        pod = self.standbys[record.API]["spec"]["template"]["spec"]
        [volume] = [
            item for item in pod["volumes"] if item["name"] == "eligibility"
        ]
        volume["configMap"]["name"] = "old-list"
        self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual([], self.patches)

    def test_failed_save_after_replace_restores_the_previous_record(self):
        original = private_io.write_json

        def lose_reply(fd, name, value, **options):
            original(fd, name, value, **options)
            if name == record.STATE and value["active"]["slot"] == "seed":
                raise OSError

        with patch.object(private_io, "write_json", lose_reply):
            self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual(["seed", self.current], self.patches)

    def test_cold_standby_is_ready_before_the_switch(self):
        self.standbys[record.API]["spec"]["replicas"] = 0
        self.probes.clear()
        self.assertEqual(0, self.leave()[0])
        self.assertEqual(1, self.replicas["seed"])
        self.assertEqual("seed", self.routed)
        self.assertIn((SEED_POD_IP, "seed", "/readyz"), self.probes)
        self.assertIn((SERVICE_IP, "seed", "/readyz"), self.probes)

    def test_previous_catalog_must_match_the_shared_encoder(self):
        self.cfg["embedding"][embedding.CATALOG_MANIFEST] = (
            embedding.C1_MODEL_DIGEST
        )
        code, _ = self.leave()
        self.assertEqual(1, code)
        self.assert_unchanged()
        self.assertEqual([], self.patches)

    def test_a_hole_in_the_previous_index_prevents_return(self):
        self.seed.documents.pop(self.rows[-1]["id"])
        self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual([], self.patches)

    def test_missing_index_or_deployment_refuses_before_switching(self):
        self.preflight_client.request.side_effect = None
        self.preflight_client.request.return_value = (404, {})
        self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.preflight_client.request.return_value = (200, {})
        del self.standbys[record.API]
        self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual([], self.patches)

    def test_bad_standby_restores_the_original_replica_count(self):
        self.standbys[record.API]["spec"]["replicas"] = 0
        self.manifests["seed"] = "0" * 64
        self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual(0, self.replicas["seed"])
        self.assertEqual([], self.patches)

    def test_timed_out_patch_is_fenced_even_when_it_lands_late(self):
        self.race = True
        self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual(["seed", self.current], self.patches)
        self.assertEqual(1, self.replicas["seed"])

    def test_failed_route_check_restores_the_cold_standby(self):
        self.standbys[record.API]["spec"]["replicas"] = 0
        original = self.cluster.probe_routed

        def reject_seed(peer, release):
            if self.routed == "seed":
                raise ValueError
            original(peer, release)

        with patch.object(self.cluster, "probe_routed", reject_seed):
            self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual(["seed", self.current], self.patches)
        self.assertEqual(0, self.replicas["seed"])

    def test_record_failure_after_switch_restores_the_site(self):
        original = private_io.write_json

        def fail_commit(fd, name, value, **options):
            if name == record.STATE and value["active"]["slot"] == "seed":
                raise OSError
            original(fd, name, value, **options)

        with patch.object(private_io, "write_json", fail_commit):
            self.assertEqual(1, self.leave()[0])
        self.assert_unchanged()
        self.assertEqual(["seed", self.current], self.patches)
        self.assertEqual(1, self.replicas["seed"])


class NightlyCuts(RefreshFixture):
    """Reopen the files and the two remote stores after each write."""

    def setUp(self):
        super().setUp()
        self.objects = {}
        self.tracing = False

    def target(self, slot):
        self.assertEqual(1, self.replicas[slot])
        return slot, f"192.0.2.{list(self.manifests).index(slot) + 20}"

    def serving_slot(self, peer):
        if peer == SERVICE_IP:
            return self.routed
        return list(self.manifests)[int(peer.split(".")[-1]) - 20]

    def save_cut(self, step):
        folder = self.copies / str(len(self.cuts))
        shutil.copytree(self.root, folder)
        remote = copy.deepcopy(
            (
                self.routed,
                self.annotations,
                self.manifests,
                self.standbys,
                self.withdrawn,
                self.withdrawal_data,
                self.withdrawal_version,
                self.objects,
                self.indexes,
                self.users,
                self.patches,
            )
        )
        self.cuts.append((step, folder, remote))

    def reopen(self, folder, remote):
        self.root.rename(folder.with_suffix(".used"))
        shutil.copytree(folder, self.root)
        (
            self.routed,
            self.annotations,
            self.manifests,
            self.standbys,
            self.withdrawn,
            self.withdrawal_data,
            self.withdrawal_version,
            self.objects,
            self.indexes,
            self.users,
            self.patches,
        ) = remote
        self.cluster = refresh_cluster.Cluster(self.cfg, self.tick + 60)
        self.cluster.call = self.kube_call
        self.cluster.target = lambda row: self.target(row["slot"])
        self.cluster.endpoints = self.endpoints
        self.probes = []
        self.embedding_inputs = []
        self.bundle = CatalogBundle.load(
            Path(self.state()["active"]["bundle_path"]),
            expected_manifest_sha256=self.manifests[
                self.state()["active"]["slot"]
            ],
        )

    def create(self, kind, name, **fields):
        if kind == "Deployment":
            slot = fields["spec"]["selector"]["matchLabels"][record.SLOT]
            self.manifests[slot] = self.bundle.manifest_sha256
            self.standbys[name] = self.deployment(slot)
            self.standbys[name]["spec"] = fields["spec"]
        else:
            self.objects[kind.lower(), name] = fields
        self.save_cut(kind)

    def change_standby(self, verb, kind, deployment, *args):
        super().change_standby(verb, kind, deployment, *args)
        self.objects.pop((kind, deployment), None)
        if self.tracing:
            self.save_cut(f"{verb} {kind}")

    def trace_night(self):
        patch_route = self.patch_route

        def write(*args, **options):
            save(*args, **options)
            self.save_cut(args[1])

        def request(*args, **options):
            status, result = self.opensearch(*args, **options)
            if args[1] in {"PUT", "DELETE"} or args[2].endswith("/_bulk"):
                self.save_cut(f"{args[1]} {args[2]}")
            return status, result

        def switch(args):
            patch_route(args)
            self.save_cut("selector")

        def remove(path, *args, **options):
            unlink(path, *args, **options)
            if "dir_fd" in options and not str(path).startswith(".record-"):
                self.save_cut("unlink")

        def file_step(operation):
            def write(path, *args, **options):
                result = operation(path, *args, **options)
                if "dir_fd" in options or self.root in Path(path).parents:
                    self.save_cut(operation.__name__)
                return result

            return write

        save, unlink = private_io.write_file, os.unlink
        self.tracing = True
        with (
            patch.object(self, "patch_route", switch),
            patch.object(self.cluster, "create", self.create),
            patch.object(refresh_candidate, "deploy", self.deploy_candidate),
            patch.object(private_io, "write_file", write),
            patch.object(os, "unlink", remove),
            patch.object(os, "rmdir", file_step(os.rmdir)),
            patch.object(Path, "mkdir", file_step(Path.mkdir)),
            patch.object(Path, "rename", file_step(Path.rename)),
            patch.object(Path, "replace", file_step(Path.replace)),
            patch.object(transport.OpenSearchClient, "request", request),
        ):
            self.assertEqual(
                "refreshed", self.run_cli("--scheduled")[1]["status"]
            )
        self.tracing = False

    def check_page(self, release):
        slot = release["slot"]
        self.assertEqual(slot, self.routed)
        self.cluster.verify_route(release, self.state()["service_uid"])
        index = self.indexes[refresh_preflight.catalog_index_name(release)]
        spec = self.standbys[record.name(slot)]["spec"]
        name = refresh_cluster.withdrawal_list(spec)
        data = self.cluster.get("configmap", name)["data"]
        hidden = eligibility.parse(data[eligibility.FILE_NAME].encode()).ids
        self.assertIn(self.hidden, index.documents)
        self.assertNotIn(self.hidden, index.documents.keys() - hidden)
        self.assertIn(self.automatic, index.documents)
        self.assertIn(self.automatic, hidden)
        if refresh_export.offered(self.root).exists():
            downloaded = self.downloaded(during_write=True)
            self.assertNotIn(self.hidden, downloaded)
            self.assertNotIn(self.automatic, downloaded)

    def check_cut(self, old, serving, newest):
        state = self.state()
        self.check_page(newest if self.routed == newest["slot"] else serving)
        report = self.check_public()
        self.assertEqual(1, report["waiting_for_refresh"])
        self.assertEqual(
            "incomplete" if "pending" in state else "checked", report["status"]
        )
        self.assertIn(self.automatic, self.withdrawn)
        if "pending" in state:
            self.assertEqual(
                "rolled_back", refresh.run(self.cfg, rollback=True)["status"]
            )
            self.check_page(serving)
        state = self.state()
        previous = state.get("previous")
        if previous and not state.get("previous_unserved"):
            slot = previous["slot"]
            self.assertIn(record.name(slot), self.standbys)
            self.assertEqual(
                "restored", refresh.run(self.cfg, restore=True)["status"]
            )
            self.check_page(previous)
            return
        self.assertEqual(
            "no_previous_catalog",
            refresh.run(self.cfg, restore=True)["reason"],
        )
        self.assertEqual("refreshed", self.run_window(day=18)["status"])
        self.check_page(self.state()["active"])
        index = refresh_preflight.catalog_index_name(old)
        self.assertNotIn(index, self.indexes)
        self.assertFalse(self.users[scoped_query_user(index)].values)
        self.assertNotIn(old["slot"], self.replicas)
        self.assertFalse((self.root / old["slot"]).exists())
        self.assertFalse(self.objects)
        self.assertNotIn("retiring", self.state())

    def test_restart_after_each_write_of_a_changed_night(self):
        self.copies = Path(self.enterContext(TemporaryDirectory()))
        self.cuts = []
        self.hidden = self.rows[0]["id"]
        self.automatic = self.rows[1]["id"]
        self.time.time.side_effect = lambda: self.wall.timestamp()
        self.use_patch(scan_pair, "operator_time", self.time.time)
        self.withdrawn[self.automatic] = {
            "evidence": "private",
            "observed_at": "2026-12-15T18:00:00Z",
        }
        self.withdrawn[self.hidden] = {
            "evidence": "manual",
            "observed_at": "2026-12-15T18:00:00Z",
        }
        self.run_window()
        self.extent(EXTENT_A)
        self.set_window(day=16)
        self.run_cli("--scheduled")
        old, serving = self.state()["previous"], self.state()["active"]
        for kind in ("configmap", "secret"):
            self.objects[kind, record.name(old["slot"])] = {}
        # A second withdrawal falls between the two comparisons. The
        # newest catalog will have fresh text but the way back won't.
        self.withdrawn[self.automatic]["observed_at"] = "2026-12-16T21:00:00Z"
        self.rows[1]["notes"] = "New public description"
        self.extent(EXTENT_B)
        self.set_window(day=17)
        self.trace_night()
        newest = self.state()["active"]
        steps = {step for step, *_ in self.cuts}
        self.assertLessEqual(
            {
                "delete deployment",
                "selector",
                "Deployment",
                "Secret",
                "ConfigMap",
                record.STATE,
            },
            steps,
        )
        for number, (step, folder, remote) in enumerate(self.cuts):
            with self.subTest(number=number, step=step):
                self.reopen(folder, remote)
                self.check_cut(old, serving, newest)

    def test_deletion_resumes_even_on_a_duplicate_start(self):
        self.run_window()
        self.extent(EXTENT_A)
        self.run_window(day=16)
        old = self.state()["previous"]
        self.extent(EXTENT_B)
        real = self.cluster.call

        def lose_reply(verb, kind, *args, **options):
            result = real(verb, kind, *args, **options)
            if (verb, kind) == ("delete", "deployment"):
                raise TimeoutError
            return result

        with (
            patch.object(self.cluster, "call", lose_reply),
            self.assertRaises(TimeoutError),
        ):
            self.run_window(day=17)
        self.assertEqual(old, self.state()["retiring"])
        self.assertFalse(self.state().get("previous"))
        self.assertEqual("already_started", self.run_window(day=17)["reason"])
        self.assertNotIn("retiring", self.state())
        self.assertNotIn(
            refresh_preflight.catalog_index_name(old), self.indexes
        )

    def test_resuming_retirement_preserves_the_standby(self):
        self.run_window()
        self.extent(EXTENT_A)
        self.run_window(day=16)
        state = self.state()
        old = state.pop("previous")
        state["retiring"] = old
        state["previous"] = {**self.cfg["seed"], "slot": "seed"}
        (self.root / record.STATE).write_bytes(canonical_json(state))
        self.set_window(day=17)
        delete = retirement._delete

        def slow(*args):
            self.advance(125)
            return delete(*args)

        with patch.object(retirement, "_delete", slow):
            result = refresh.run(self.cfg)
        self.assertEqual("unchanged", result["status"])
        self.assertNotIn("retiring", self.state())
        self.assertEqual(state["previous"], self.state()["previous"])
        self.assertNotIn(
            refresh_preflight.catalog_index_name(old), self.indexes
        )

    def test_retirement_refuses_a_standby_slot_or_index(self):
        self.run_window()
        self.extent(EXTENT_A)
        self.run_window(day=16)
        state = self.state()
        old = state["previous"]
        for collision in (old, {**old, "slot": "e" * 16}):
            state["retiring"] = collision
            (self.root / record.STATE).write_bytes(canonical_json(state))
            with self.assertRaisesRegex(ValueError, "verification_failed"):
                self.run_window(day=17)
            self.assertEqual(state, self.state())
            self.assertIn(
                refresh_preflight.catalog_index_name(old), self.indexes
            )

    def test_retirement_cannot_delete_the_serving_or_first_slot(self):
        self.run_window()
        state = self.state()
        first = state.pop("previous")
        for target in (first, state["active"]):
            state["retiring"] = target
            (self.root / record.STATE).write_bytes(canonical_json(state))
            with self.assertRaises(ValueError):
                self.run_window(day=16)
            self.assertEqual(state, self.state())
            self.assertIn(self.routed, self.replicas)
            self.assertIn(self.seed.index, self.indexes)


class RefreshTests(RefreshFixture):
    def test_an_unreachable_index_is_not_a_mismatch(self):
        self.extent(EXTENT_A)
        self.set_window()
        failure = transport.TransportError(
            "catalog_transport_peer_invalid", transport="refused"
        )
        with patch.object(
            reuse, "verify_stored_inventory", side_effect=failure
        ):
            code, result = self.run_cli("--record-scheduled-result")
        self.assertEqual((1, "failed"), (code, result["status"]))
        self.assertEqual("TransportError", result["exception"])
        self.assertEqual("verify_inventory", result["stage"])
        self.assertNotIn("recovery.md", result.get("next_step", ""))

    def test_a_quiet_night_rejects_a_hole_or_wrong_digest(self):
        self.extent(EXTENT_A)
        self.set_window()
        code, result = self.run_cli("--record-scheduled-result")
        self.assertEqual((0, "unchanged"), (code, result["status"]))
        active = self.state()["active"]
        last = json.loads((self.root / "last-run.json").read_bytes())
        key = self.rows[-1]["id"]
        self.seed.documents[key]["depositar_document_sha256"] = "0" * 64
        for day in (16, 17):
            self.set_window(day)
            code, result = self.run_cli("--record-scheduled-result")
            self.assertEqual((1, "failed"), (code, result["status"]))
            self.assertEqual("refresh_index_mismatch", result["reason"])
            self.assertIn("next_step", result)
            self.assertEqual(active, self.state()["active"])
            status = json.loads((self.root / "last-run.json").read_bytes())
            self.assertEqual(
                last["last_success_at"], status["last_success_at"]
            )
            self.assertFalse(self.patches)
            self.seed.documents.pop(key, None)

    def test_disk_shortage_stops_before_the_journal_and_sync(self):
        self.set_window()
        bundle = Path(self.cfg["seed"]["bundle_path"])
        size = sum(file.stat().st_size for file in bundle.iterdir())
        free = 2 * (size + 100_000_000) - 1
        with patch(
            "shutil.disk_usage", return_value=SimpleNamespace(free=free)
        ):
            code, result = self.run_cli("--record-scheduled-result")
        self.assertEqual((1, "refresh_space"), (code, result["reason"]))
        self.assertIn("1 byte", result["next_step"])
        self.assertIn("Make room", result["next_step"])
        self.assertEqual(1, result["missing_bytes"])
        self.assertEqual(1, refresh_status.last_refresh()["missing_bytes"])
        self.assertFalse((self.root / record.STATE).exists())
        self.assertFalse(self.patches)
        with patch.object(
            refresh_status, "STATUS_FILE", self.root / "last-run.json"
        ):
            self.assertEqual(refresh_status.check(), "refresh_space")

    def test_missing_index_size_stops_before_sync(self):
        self.set_window()
        self.preflight_client.request.side_effect = None
        self.preflight_client.request.return_value = (200, {})
        code, report = self.run_cli("--record-scheduled-result")
        self.assertEqual((1, "refresh_space"), (code, report["reason"]))
        self.assertIn("index size", report["next_step"])
        self.assertEqual(
            "index_size", refresh_status.last_refresh()["space_error"]
        )
        self.assertFalse((self.root / record.STATE).exists())

    def overcount(self):
        page_for = keyset_page

        def short_page(rows, after, limit):
            page = page_for(rows, after, limit)
            if after is None:
                page["count"] += 1
            return page

        self.use_patch(sys.modules[__name__], "keyset_page", short_page)
        return self.use_patch(visibility, "dataset_state")

    def test_exact_counts_cannot_hide_a_public_dataset(self):
        missing = self.rows.pop()["id"]
        lookup = self.use_patch(
            visibility, "dataset_state", return_value=visibility.PUBLIC
        )
        result = self.run_window()
        self.assertEqual("paused", result["status"])
        self.assertEqual("refresh_unconfirmed_missing", result["reason"])
        self.assertEqual(missing, lookup.call_args.args[0])
        self.assertFalse(self.withdrawn)
        self.assertFalse(self.patches)

    def test_short_scans_keep_public_datasets_until_confirmed(self):
        missing = self.rows.pop()["id"]
        lookup = self.overcount()
        for day, answer in enumerate(
            [visibility.PUBLIC, visibility.UNKNOWN], 15
        ):
            if answer == visibility.UNKNOWN:
                self.withdrawn[missing] = {
                    "evidence": "manual",
                    "observed_at": "2026-12-15T18:05:00Z",
                }
            lookup.return_value = answer
            self.set_window(day)
            code, result = self.run_cli()
            self.assertEqual((1, "paused"), (code, result["status"]))
            self.assertEqual("refresh_unconfirmed_missing", result["reason"])
            self.assertEqual(8, self.state()["active"]["documents"])
        self.assertEqual([], self.patches)
        lookup.return_value = visibility.NOT_FOUND
        self.set_window(17)
        code, result = self.run_cli()
        self.assertEqual((0, "refreshed"), (code, result["status"]))
        self.assertEqual(7, self.state()["active"]["documents"])
        self.assertEqual(missing, lookup.call_args.args[0])

    def test_overcount_alone_does_not_stop_the_refresh(self):
        lookup = self.overcount()
        self.assertEqual("refreshed", self.run_window()["status"])
        lookup.assert_not_called()

    def test_short_scans_check_membership_under_the_site_filter(self):
        missing = self.rows.pop()
        self.overcount().return_value = visibility.PUBLIC
        site = replace(ckan.SITE, filter="organization:parks")
        self.use_patch(ckan, "SITE", site)
        query = self.use_patch(
            ckan,
            "_fetch_result",
            return_value={"count": 1, "results": [missing]},
        )
        self.assertEqual("paused", self.run_window()["status"])
        query.return_value = {"count": 0, "results": []}
        self.assertEqual("refreshed", self.run_window(16)["status"])
        self.assertFalse(self.withdrawn)
        params = parse_qs(urlsplit(query.call_args.args[0].full_url).query)
        self.assertEqual(
            [f"organization:parks AND id:{missing['id']}"], params["fq"]
        )

    def test_short_scans_use_hourly_confirmation_without_another_lookup(self):
        missing = self.rows.pop()["id"]
        self.withdrawn[missing] = {
            "evidence": visibility.PRIVATE,
            "observed_at": "2026-12-15T18:05:00Z",
        }
        lookup = self.overcount()
        self.assertEqual("refreshed", self.run_window()["status"])
        lookup.assert_not_called()

    def check_return(self, expected, *, waiting=0, status="checked"):
        key = self.rows[0]["id"]
        result = self.check_public()
        self.assertEqual(status, result["status"])
        self.assertEqual(expected, key in self.withdrawn)
        self.assertEqual(waiting, result["waiting_for_refresh"])

    def withdraw_first(self):
        self.set_window()
        self.time.time.side_effect = lambda: self.wall.timestamp()
        self.use_patch(scan_pair, "operator_time", self.time.time)
        self.withdrawn[self.rows[0]["id"]] = {
            "evidence": "private",
            "observed_at": "2026-12-15T18:00:00Z",
        }

    def test_night_hour_and_return_keep_a_private_dataset_hidden(self):
        self.set_window()
        key = self.rows.pop()["id"]
        lookup = self.use_patch(
            visibility, "dataset_state", return_value=visibility.PRIVATE
        )
        self.assertFalse(self.withdrawn)
        self.assertEqual("refreshed", self.run_cli()[1]["status"])
        self.assertEqual(key, lookup.call_args.args[0])
        self.assertNotIn(key, self.downloaded())
        self.assertEqual("checked", self.check_public()["status"])
        self.assertEqual(
            "restored", self.run_cli("--use-previous")[1]["status"]
        )
        self.assertNotIn(key, self.downloaded())
        self.assertEqual("private", self.withdrawn[key]["evidence"])

    def test_failed_withdrawal_stops_before_switching(self):
        self.set_window()
        self.rows.pop()
        self.use_patch(
            visibility, "dataset_state", return_value=visibility.NOT_FOUND
        )
        with patch.object(watchdog, "publish", side_effect=OSError):
            self.assertEqual("failed", self.run_cli()[1]["status"])
        self.assertEqual("seed", self.routed)
        self.assertFalse(self.patches)

    def test_resume_and_repeat_keep_the_first_withdrawal(self):
        self.set_window()
        removed, manual = (self.rows.pop()["id"] for _ in range(2))
        self.withdrawn[manual] = {
            "evidence": "manual",
            "observed_at": "2026-12-15T18:00:00Z",
        }
        self.withdrawal_data[eligibility.CHECKED_AT] = "1"
        lookup = self.use_patch(
            visibility, "dataset_state", return_value=visibility.NOT_FOUND
        )
        with patch.object(prepare, "build_candidate", side_effect=OSError):
            self.assertEqual("failed", self.run_cli()[1]["status"])
        self.assertEqual("seed", self.routed)
        self.assertEqual("manual", self.withdrawn[manual]["evidence"])
        self.assertEqual("not_found", self.withdrawn[removed]["evidence"])
        self.assertEqual("1", self.withdrawal_data[eligibility.CHECKED_AT])
        self.assertEqual("resumed", self.run_cli("--resume")[1]["status"])
        self.set_window(16)
        self.assertEqual("refreshed", self.run_cli()[1]["status"])
        self.assertEqual(2, self.withdrawal_version)
        self.assertEqual(3, lookup.call_count)
        self.assertNotIn(removed, self.downloaded())

    def test_return_to_previous_cannot_show_withdrawn_text(self):
        self.withdraw_first()
        key = self.rows[0]["id"]
        self.rows[0]["notes"] = "New public description"
        self.assertEqual("refreshed", self.run_cli()[1]["status"])
        report = self.check_public()
        code, result = self.run_cli("--use-previous")
        self.assertEqual((0, "restored"), (code, result["status"]))
        active = self.state()["active"]
        settings = Settings(
            REVISION,
            active["manifest"],
            Path(active["bundle_path"]),
            Path(self.cfg["api_key"]),
            eligibility_root=self.root,
        )
        bundle = CatalogBundle.load(
            settings.bundle_path,
            expected_manifest_sha256=settings.manifest_sha256,
        )
        self.assertEqual("Public dataset metadata", bundle.by_id[key]["notes"])
        data = self.cluster.get("configmap", "eligibility-fixture")["data"]
        path = self.root / eligibility.FILE_NAME
        path.write_text(data[eligibility.FILE_NAME])
        with self.subTest("search"):
            excluded = withdrawals(settings).ids
            with (
                patch.object(index, "load_binding"),
                patch.object(index, "service_address"),
                patch.object(index.ssl, "create_default_context"),
            ):
                client = index.IndexClient(bundle, excluded)
            self.assertEqual(
                {"bool": {"must_not": [{"ids": {"values": [key]}}]}},
                client.dataset_filter,
            )
        with self.subTest("download"):
            self.assertNotIn(key, self.downloaded())
        with self.subTest("summary"):
            with self.assertRaises(eligibility.EligibilityError):
                evidence.select_datasets([key], bundle, settings)
        self.assertEqual(1, report["waiting_for_refresh"])

    def test_identical_text_can_return_after_one_changed_night(self):
        self.withdraw_first()
        self.rows[1]["notes"] = "Another change"
        self.assertEqual("refreshed", self.run_window()["status"])
        self.check_return(False)

    def test_changed_text_waits_for_the_routed_catalog(self):
        self.withdraw_first()
        self.rows[0]["notes"] = "New public description"
        self.check_return(True, waiting=1)
        self.assertEqual("refreshed", self.run_window()["status"])
        active = self.state()["active"]
        catalog = CatalogBundle.load(
            Path(active["bundle_path"]),
            expected_manifest_sha256=active["manifest"],
        )
        self.assertIn(
            "New public description", catalog.documents[0]["content"]
        )
        self.check_return(True, waiting=1)
        self.assertEqual("unchanged", self.run_window(day=16)["status"])
        self.check_return(True, waiting=1)
        self.rows[1]["notes"] = "Another change"
        self.assertEqual("refreshed", self.run_window(day=17)["status"])
        self.check_return(False)

    def test_unchanged_manual_refresh_allows_return(self):
        self.withdraw_first()
        self.extent(EXTENT_A)
        self.check_return(True, waiting=1)
        self.assertEqual("unchanged", self.run_window()["status"])
        self.check_return(False)

    def test_failed_night_after_comparison_keeps_withdrawal(self):
        self.withdraw_first()
        self.block_candidate_writes = False
        _, result = self.run_cli("--record-scheduled-result")
        self.assertEqual("failed", result["status"])
        self.assertEqual("2026-12-15", self.state()["day"])
        self.check_return(True, waiting=1)

    def test_missing_at_night_waits_for_the_next_catalog(self):
        self.withdraw_first()
        row = self.rows.pop(0)
        self.assertEqual("refreshed", self.run_window()["status"])
        self.rows.insert(0, row)
        self.check_return(True)
        self.assertEqual("refreshed", self.run_window(day=16)["status"])
        self.check_return(False)

    def test_only_a_new_file_size_reaches_the_routed_catalog(self):
        self.extent(EXTENT_A)
        file: dict[str, str | int] = {
            "name": "samples.csv",
            "format": "CSV",
            "size": 100,
        }
        self.rows[0]["resources"] = [file]
        self.assertEqual(self.run_window()["status"], "refreshed")
        file["size"] = 120
        result = self.run_window(day=16)
        self.assertEqual(result["status"], "refreshed")
        self.assertEqual(
            result["diff"], {"added": 0, "missing": 0, "changed": 1}
        )
        active = self.state()["active"]
        display = catalog_display_metadata(
            Path(active["bundle_path"]), active["manifest"]
        )
        [resource] = display[self.rows[0]["id"]]["resources"]
        self.assertEqual(resource["size"], 120)
        file["size"] = "120.0"
        self.assertEqual(self.run_window(day=17)["status"], "unchanged")

    def test_refresh_validates_the_active_catalog_once_before_sync(self):
        active = self.cfg["seed"]["manifest"]
        self.extent(EXTENT_A)
        self.rows[0]["internal_note"] = "new"

        def active_reads():
            return [
                call
                for call in load.call_args_list
                if call.kwargs["expected_manifest_sha256"] == active
            ]

        def check_baseline(*args, **kwargs):
            self.assertEqual(len(active_reads()), 1)
            return self.sync_bundle(*args, **kwargs)

        with (
            patch.object(
                CatalogBundle, "load", wraps=CatalogBundle.load
            ) as load,
            patch.object(sync, "sync", side_effect=check_baseline) as run,
        ):
            result = self.run_window()
        run.assert_called_once()
        self.assertEqual(len(active_reads()), 1)
        self.assertEqual(result["status"], "unchanged")

    def test_stale_checkout_or_late_lock_cannot_start_a_refresh(self):
        self.set_window()
        self.cfg["seed"]["revision"] = "2" * 40
        with self.assertRaisesRegex(ValueError, "revision_mismatch"):
            refresh.run(self.cfg)
        self.cfg["seed"]["revision"] = REVISION
        self.clock.now.side_effect = [
            self.wall,
            self.wall + timedelta(minutes=2),
        ]
        with self.assertRaisesRegex(
            ValueError, "start_window_missed_after_lock"
        ):
            refresh.run(self.cfg)
        self.assertFalse((self.root / record.STATE).exists())

    def test_bad_file_limit_names_the_setting_in_the_public_report(self):
        self.set_window()
        self.cfg["files"]["per_night"] = "private-value"
        code, report = self.run_cli("--record-scheduled-result")
        self.assertEqual(1, code)
        self.assertEqual(
            "k3s_refresh_file_limit_invalid", report["error_code"]
        )
        self.assertIn("files.per_night", report["next_step"])
        self.assertIn("0 or more", report["next_step"])
        public = (self.root / "last-run.json").read_text()
        self.assertEqual(report["next_step"], json.loads(public)["next_step"])
        self.assertNotIn("private-value", public + json.dumps(report))
        self.assertFalse(self.patches)

    def test_manual_recovery_before_the_first_night(self):
        self.set_window()
        for flag in ("--rollback", "--resume", "--use-previous"):
            with self.subTest(flag=flag):
                code, report = self.run_cli(flag)
                self.assertEqual(1, code)
                self.assertEqual("no_previous_catalog", report["reason"])
        self.assertFalse((self.root / record.STATE).exists())
        self.assertFalse(self.patches)

    def test_install_and_hourly_check_after_a_lost_return(self):
        self.run_window()
        self.assertEqual(0, self.run_cli("--use-previous")[0])
        self.assertEqual("seed", self.routed)
        journal = self.root / record.STATE
        journal.unlink()
        self.set_window(day=16)
        code, report = self.run_cli()
        self.assertEqual(1, code)
        missing = "k3s_refresh_journal_missing"
        self.assertEqual(missing, report["error_code"])
        service = self.cluster.get("service", record.API)
        with self.subTest("recovery"):
            with (
                patch.object(install_recovery, "_get", return_value=service),
                self.assertRaisesRegex(record.RefreshStateError, missing),
            ):
                install_recovery._recovery([{"status": "deployed"}], False)
        with self.subTest("hourly"):
            with self.assertRaisesRegex(
                record.RefreshStateError, missing
            ) as error:
                self.check_public()
            blocked = watchdog.blocked(error.exception, "verify_active")
            self.assertEqual(missing, blocked["error_code"])
            self.assertEqual(report["next_step"], blocked["next_step"])
        seed = self.cfg["seed"]
        image = self.cfg["embedding"]
        with (
            self.subTest("start"),
            patch.object(nightly, "get", return_value=canonical_json(service)),
            patch.object(
                nightly.catalog, "read", return_value={"embedding": image}
            ),
            patch.object(nightly.inputs, "write"),
            patch.object(nightly.units, "switch_timers"),
            patch.object(
                nightly.subprocess, "run", return_value=Mock(returncode=0)
            ),
            self.assertRaisesRegex(record.RefreshStateError, missing),
        ):
            nightly._start(self.root, "fixture", seed, {})
        self.assertFalse(journal.exists())

    def test_missing_program_is_not_a_missing_catalog(self):
        self.set_window()
        with (
            patch.object(self.cluster, "call", self.cluster_call),
            patch.object(
                subprocess, "run", side_effect=FileNotFoundError("kubectl")
            ),
        ):
            code, report = self.run_cli()
        self.assertEqual(1, code)
        self.assertEqual("get", report["kubectl_subcommand"])
        self.assertNotEqual(
            "k3s_refresh_catalog_unreadable", report.get("error_code")
        )
        with patch.object(
            source_identity,
            "require_clean_revision",
            side_effect=FileNotFoundError("git"),
        ):
            code, report = self.run_cli()
        self.assertEqual(1, code)
        self.assertNotEqual(
            "k3s_refresh_catalog_unreadable", report.get("error_code")
        )

    def test_failed_manual_rollback_keeps_a_current_download(self):
        self.set_window()
        self.assertEqual(0, self.run_cli()[0])
        archive = refresh_export.offered(self.root)
        saved = archive.read_bytes()
        for hour in (10, 22):
            self.wall = self.wall.replace(hour=hour)
            with patch.object(
                self.cluster, "verify_route", side_effect=TimeoutError
            ):
                self.assertEqual(1, self.run_cli("--rollback")[0])
            self.assertEqual(saved, archive.read_bytes())

    def test_a_different_service_cannot_inherit_the_journal(self):
        self.run_window()
        service = self.cluster.get("service", record.API)
        service["metadata"]["uid"] = "replacement"
        with patch.object(self.cluster, "get", return_value=service):
            code, report = self.run_cli("--resume")
        self.assertEqual(1, code)
        self.assertEqual(
            "k3s_refresh_journal_mismatch", report.get("error_code")
        )

    def test_recovery_on_the_same_slot_can_leave_a_stale_switch(self):
        self.extent(EXTENT_A)
        self.run_window()
        path = self.root / record.STATE
        old = path.read_bytes()
        self.extent(EXTENT_B)
        # A recovery can save the day and candidate but leave the switch
        # from the earlier night in place.
        with patch.object(
            self.cluster, "verify_route", wraps=self.cluster.verify_route
        ) as verify:
            verify.side_effect = [DEFAULT, TimeoutError, DEFAULT]
            with self.assertRaises(TimeoutError):
                self.run_window(day=16)
        recovered = self.state()
        self.assertEqual(json.loads(old)["active"], recovered["active"])
        self.assertNotEqual(
            json.loads(old)["catalog_switch"]["id"],
            self.annotations[record.SWITCH],
        )
        path.write_bytes(old)
        self.set_window(day=17)
        code, report = self.run_cli()
        self.assertEqual(1, code)
        self.assertEqual("k3s_refresh_journal_mismatch", report["error_code"])
        recovered["catalog_switch"] = json.loads(old)["catalog_switch"]
        path.write_bytes(canonical_json(recovered))
        self.assertEqual("checked", self.check_public()["status"])
        self.assertEqual("refreshed", self.run_cli()[1]["status"])

    def test_rollback_can_clear_pending_without_updating_the_switch(self):
        self.reject_routed = True
        with (
            patch.object(recovery, "recover", side_effect=InterruptedError),
            self.assertRaises(InterruptedError),
        ):
            self.run_window()
        pending = self.state()
        self.assertEqual(
            "rolled_back", self.run_window(rollback=True)["status"]
        )
        recovered = self.state()
        self.assertEqual(pending["day"], recovered["day"])
        recovered["catalog_switch"] = pending["catalog_switch"]
        (self.root / record.STATE).write_bytes(canonical_json(recovered))
        self.assertEqual("resumed", self.run_cli("--resume")[1]["status"])

    def test_lost_journal_after_return_cannot_forget_the_rejection(self):
        self.extent(EXTENT_A)
        self.run_window()
        journal = self.root / record.STATE
        old = journal.read_bytes()
        self.extent(EXTENT_B)
        self.run_window(day=16)
        self.assertEqual(0, self.run_cli("--use-previous")[0])
        self.assertEqual("seed", self.routed)
        self.set_window(day=23)
        for saved in (None, old):
            with self.subTest(backup=saved is not None):
                journal.unlink(missing_ok=True)
                if saved:
                    journal.write_bytes(saved)
                    journal.chmod(0o600)
                self.patches.clear()
                for args in (("--resume",), ("--record-scheduled-result",)):
                    code, report = self.run_cli(*args)
                    self.assertEqual(1, code)
                    self.assertIn("refresh.json", report["next_step"])
                    self.assertFalse(self.patches)
                self.assertEqual("seed", self.routed)
                self.assertEqual(saved is not None, journal.exists())

    def test_refresh_accepts_a_journal_without_a_current_switch(self):
        self.extent(EXTENT_A)
        self.run_window()
        prior_switch = {"slot": "seed", "id": "an-earlier-switch"}
        for day, extent, switch_fields in (
            (16, EXTENT_B, {}),
            (17, EXTENT_A, {"catalog_switch": prior_switch}),
        ):
            with self.subTest(switch_fields=switch_fields):
                state = self.state()
                del state["catalog_switch"]
                (self.root / record.STATE).write_bytes(
                    canonical_json({**state, **switch_fields})
                )
                self.extent(extent)
                self.run_window(day=day)
                switch = self.state()["catalog_switch"]
                self.assertEqual(self.routed, switch["slot"])
                self.assertNotEqual(state["active"]["slot"], self.routed)

    def test_missing_bundle_stops_before_the_source_and_names_the_copy(self):
        self.set_window()
        self.cfg["seed"]["bundle_path"] = str(self.root / "missing")
        code, report = self.run_cli()
        self.assertEqual(1, code)
        self.assertIn("catalog", report["next_step"])
        self.assertNotIn(str(self.root), json.dumps(report))
        self.assertFalse((self.root / record.STATE).exists())
        self.assertFalse(self.patches)

    def test_resume_keeps_the_hold_when_the_active_catalog_is_missing(self):
        self.run_window()
        self.assertEqual(0, self.run_cli("--use-previous")[0])
        state = self.state()
        bundle = Path(state["active"]["bundle_path"])
        bundle.rename(bundle.with_name("missing"))
        code, report = self.run_cli("--resume")
        self.assertEqual(1, code)
        self.assertIn("catalog", report["next_step"])
        self.assertEqual(state, self.state())

    def test_lost_journal_and_restored_download_keep_withdrawal(self):
        self.set_window()
        self.run_cli()
        archive = refresh_export.offered(self.root)
        old = archive.read_bytes()
        key = self.rows[0]["id"]
        self.assertIn(key, self.downloaded())
        with patch.object(watchdog, "time", self.time):
            watchdog.run(self.cfg, watchdog.WITHDRAW, key)
        self.assertFalse(archive.exists())
        archive.write_bytes(old)
        (self.root / record.STATE).unlink()
        self.set_window(day=22)
        self.assertEqual(1, self.run_cli("--record-scheduled-result")[0])
        self.assertFalse(archive.exists())
        spec = self.standbys[record.name(self.routed)]["spec"]
        name = refresh_cluster.withdrawal_list(spec)
        data = self.cluster.get("configmap", name)["data"]
        mounted = self.root / eligibility.FILE_NAME
        mounted.write_text(data[eligibility.FILE_NAME])
        listed = eligibility.Reader(self.root).current()
        self.assertEqual("manual", listed.datasets[key]["evidence"])
        self.assertNotIn(key, self.bundle.by_id.keys() - listed.ids)

    def test_stale_record_cannot_approve_a_restoration(self):
        self.extent(EXTENT_A)
        self.run_window()
        record_path = self.root / record.STATE
        old = record_path.read_bytes()
        self.extent(EXTENT_B)
        self.run_window(day=16)
        self.assertEqual(0, self.run_cli("--use-previous")[0])
        record_path.write_bytes(old)
        self.cluster.deadline = self.tick + 60
        with (
            patch.object(watchdog, "time", self.time),
            self.assertRaisesRegex(record.RefreshStateError, "mismatch"),
        ):
            watchdog.run(self.cfg, watchdog.CHECK)

    def test_wrong_checkout_identifies_both_revisions_before_sync(self):
        self.set_window()
        self.cfg["seed"]["revision"] = "private-value"
        code, report = self.run_cli()
        self.assertEqual(1, code)
        self.assertEqual("k3s_refresh_revision_mismatch", report["error_code"])
        self.assertIn("checkout", report["next_step"])
        self.assertIn("active catalog", report["next_step"])
        self.assertNotIn("private-value", json.dumps(report))
        self.assertFalse((self.root / record.STATE).exists())
        self.assertFalse(self.patches)

    def test_window_closed_after_lock_has_its_own_scheduled_reason(self):
        self.set_window()
        self.clock.now.side_effect = [
            self.wall,
            self.wall + timedelta(minutes=2),
            self.wall + timedelta(minutes=2),
        ]
        code, report = self.run_cli("--record-scheduled-result")
        self.assertEqual((1, "failed"), (code, report["status"]))
        self.assertEqual("start_window_missed_after_lock", report["reason"])
        public = json.loads((self.root / "last-run.json").read_bytes())
        self.assertEqual(report["reason"], public["reason"])
        self.assertFalse((self.root / record.STATE).exists())
        self.assertFalse(self.patches)

    def test_read_only_preflight_does_not_start_a_refresh(self):
        options = refresh_options(
            "nightly-refresh.md", "Check it without running it", "k3s-refresh"
        )
        code, report = self.run_cli(*options)
        self.assertEqual(0, code)
        self.assertEqual("ready", report["status"])
        self.assertEqual(
            report["live"],
            {
                "slot": "seed",
                "revision": REVISION,
                "catalog_day": None,
                "index": self.seed.index,
            },
        )
        self.assertIsNone(report["last_refresh"])
        self.assertEqual(
            report["kubeconfig"], {"code": "refresh_token_expiry_unknown"}
        )
        self.assertFalse((self.root / record.STATE).exists())
        self.assertEqual([], self.patches)
        self.tls_check.assert_called_once_with(self.cluster, self.cfg)
        self.preflight_client.request.assert_called_once_with(
            "GET", f"/{self.seed.index}/_mapping"
        )

    def test_preflight_says_that_the_settings_turn_the_refresh_off(self):
        # install writes none of these for a site without a refresh.
        for name in ("embedding", "ca", "admin_password"):
            self.cfg.pop(name)
        code, report = self.run_cli("--preflight")
        self.assertEqual((1, "failed"), (code, report["status"]))
        self.assertEqual("refresh_disabled", report["reason"])
        self.assertIn("#see-what-is-running", report["next_step"])

    def test_interrupted_night_supersedes_the_last_success_in_preflight(self):
        self.set_window()
        self.run_cli("--scheduled")
        success = refresh_status.last_refresh()["last_success_at"]
        self.set_window(day=16)
        with private_io.locked_directory(self.root):
            self.assertEqual(
                "product_operation_busy",
                self.run_cli("--scheduled")[1]["reason"],
            )
        with (
            patch.object(sync, "sync", side_effect=SystemExit),
            self.assertRaises(SystemExit),
        ):
            self.run_cli("--scheduled")
        self.set_window(day=16, minute=4)
        self.run_cli("--scheduled")
        self.set_window(day=16)
        for _ in range(2):
            last = self.run_cli("--preflight")[1]["last_refresh"]
            self.assertEqual("interrupted", last["status"])
            self.assertEqual("2026-12-16", last["started_on"])
            self.assertEqual(success, last["last_success_at"])
            self.assertEqual(
                "already_started", self.run_cli("--scheduled")[1]["reason"]
            )
        self.set_window(day=17)
        self.run_cli("--scheduled")
        self.assertEqual(
            "unchanged",
            self.run_cli("--preflight")[1]["last_refresh"]["status"],
        )

    def test_manual_night_does_not_replace_the_last_scheduled_result(self):
        self.set_window()
        self.run_cli("--scheduled")
        last = refresh_status.last_refresh()
        self.set_window(day=16)
        self.run_cli()
        self.assertEqual(last, self.run_cli("--preflight")[1]["last_refresh"])

    def test_preflight_reports_the_catalog_after_an_unchanged_night(self):
        with patch(
            "depositarai.operations.metadata_sync.scan_pair.operator_time",
            return_value=STARTED.timestamp(),
        ):
            self.assertEqual("refreshed", self.run_window()["status"])
        active = self.state()["active"]
        self.assertEqual(active["catalog_day"], STARTED.date().isoformat())
        self.set_window(day=16)
        self.assertEqual(
            "unchanged", self.run_cli("--record-scheduled-result")[1]["status"]
        )
        last = json.loads((self.root / "last-run.json").read_bytes())
        code, report = self.run_cli("--preflight")
        self.assertEqual(0, code)
        self.assertEqual(
            last.pop("attempt"), self.state()["scheduled_attempt"]
        )
        self.assertEqual(report["last_refresh"], last)
        self.assertEqual(
            report["live"],
            {
                "slot": self.routed,
                "revision": REVISION,
                "catalog_day": active["catalog_day"],
                "index": refresh_preflight.catalog_index_name(active),
            },
        )
        self.assertNotEqual(report["live"]["catalog_day"], self.state()["day"])

    def test_preflight_reads_the_current_copy_even_without_a_nightly_run(self):
        self.set_window()
        with (
            patch.object(refresh_cluster, "datetime", self.clock),
            patch.object(
                openssl, "expiry", return_value=self.wall + timedelta(days=30)
            ),
            patch.object(openssl, "certificates", return_value=[b"leaf"]),
        ):
            code, report = self.run_cli("--preflight", client=b"bGVhZg==")
        self.assertEqual(code, 0)
        self.assertEqual(
            report["kubeconfig"],
            {
                "code": "refresh_certificate_expiring",
                "days_left": 30,
            },
        )

    def test_scheduled_refresh_refuses_before_writing_a_journal(self):
        self.set_window()
        report = {
            "status": "blocked",
            "findings": [{"source": "ca", "code": "certificate_refused"}],
        }
        self.tls_check.side_effect = certificate_check.CertificateRefusalError(
            report
        )
        self.assertEqual(
            (1, {**report, "idle_api": "skipped"}), self.run_cli()
        )
        self.assertFalse((self.root / record.STATE).exists())
        self.assertEqual([], self.patches)

    def test_late_start_leaves_seed_and_state_untouched(self):
        self.assertEqual(
            {"status": "skipped", "reason": "outside_start_window"},
            self.run_window(minute=2),
        )
        self.assertFalse((self.root / record.STATE).exists())
        self.assertEqual("seed", self.routed)
        self.assertEqual([], self.probes)
        self.assertEqual([], self.seed.calls)

    def test_late_scheduled_start_fails_but_manual_start_skips(self):
        self.set_window(minute=2)
        for args, code, status in (
            (("--record-scheduled-result",), 1, "failed"),
            ((), 0, "skipped"),
        ):
            with self.subTest(args=args):
                self.assertEqual(
                    (
                        code,
                        {
                            "status": status,
                            "reason": "outside_start_window",
                            "idle_api": "skipped",
                            **(
                                {
                                    "kubeconfig": {
                                        "code": "refresh_token_expiry_unknown"
                                    }
                                }
                                if args
                                else {}
                            ),
                        },
                    ),
                    self.run_cli(*args),
                )
        self.assertFalse((self.root / record.STATE).exists())

    def test_busy_lock_uses_shared_cli_skip_receipt(self):
        self.set_window()
        with private_io.locked_directory(self.root):
            code, result = self.run_cli()
            scheduled = self.run_cli("--record-scheduled-result")
        self.assertEqual(0, code)
        self.assertEqual(
            {
                "schema_version": 1,
                "status": "skipped",
                "reason": "product_operation_busy",
                "idle_api": "skipped",
            },
            result,
        )
        self.assertEqual(
            (
                1,
                {
                    **result,
                    "status": "failed",
                    "kubeconfig": {"code": "refresh_token_expiry_unknown"},
                },
            ),
            scheduled,
        )
        self.assertEqual([], self.probes)
        self.assertFalse((self.root / record.STATE).exists())

    def test_duplicate_window_leaves_the_promoted_release_in_place(self):
        first = self.run_window()
        state_path = self.root / record.STATE
        recorded = state_path.read_bytes()
        calls = (list(self.patches), list(self.probes))
        self.assertEqual("refreshed", first["status"])
        self.assertEqual(
            {"status": "skipped", "reason": "already_started"},
            self.run_window(),
        )
        self.assertEqual(recorded, state_path.read_bytes())
        self.assertEqual(calls, (self.patches, self.probes))

    def test_success_writes_the_routed_catalog_for_download(self):
        self.set_window()
        with patch.object(
            subprocess, "check_output", wraps=subprocess.check_output
        ) as run:
            code, result = self.run_cli()
        self.assertEqual((0, "refreshed"), (code, result["status"]))
        count = self.state()["active"]["documents"]
        self.assertEqual(count, len(self.downloaded()))
        commands = [
            call.args[0][4]
            for call in run.call_args_list
            if str(call.args[0][3]).endswith("/previous/catalog.py")
        ]
        self.assertEqual(["search", "show"], commands)

    def test_incompatible_files_are_never_offered(self):
        self.set_window()
        original = refresh_export.export.export

        def incompatible(*args, **kwargs):
            count = original(*args, **kwargs)
            with closing(sqlite3.connect(args[1])) as db, db:
                db.execute("ALTER TABLE files DROP COLUMN canonical_format")
            return count

        with (
            patch.object(refresh_export.export, "export", incompatible),
            redirect_stderr(StringIO()) as stderr,
        ):
            _, result = self.run_cli()
        self.assertEqual("refreshed", result["status"])
        self.assertFalse(refresh_export.offered(self.root).exists())
        self.assertIn("k3s_refresh_catalog_file_failed", stderr.getvalue())

    def test_quiet_night_rebuilds_a_damaged_archive(self):
        self.set_window()
        self.run_cli()
        path = refresh_export.offered(self.root)
        expected = self.downloaded()
        data = path.read_bytes()
        path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        self.set_window(day=16)
        self.assertEqual("unchanged", self.run_cli()[1]["status"])
        self.assertEqual(expected, self.downloaded())
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertEqual(
            digest, path.with_name("made-from").read_text().split()[-1]
        )

    def test_quiet_night_keeps_the_download_until_the_revision_changes(self):
        self.set_window()
        self.run_cli()
        path = refresh_export.offered(self.root)
        before = path.read_bytes()
        stamp = path.stat().st_mtime_ns
        self.set_window(day=16)
        self.assertEqual("unchanged", self.run_cli()[1]["status"])
        self.assertEqual(stamp, path.stat().st_mtime_ns)
        self.assertEqual(before, path.read_bytes())

        routed = watchdog.routed_inputs

        def upgraded(*args, **kwargs):
            inputs = routed(*args, **kwargs)
            return replace(
                inputs, active={**inputs.active, "revision": "2" * 40}
            )

        with patch.object(watchdog, "routed_inputs", upgraded):
            refresh_export.replace_outdated(self.root / "config.json")
        self.assertNotEqual(before, path.read_bytes())

    def test_a_dataset_withdrawn_by_hand_stays_out_of_the_file(self):
        withdrawn = self.rows[0]["id"]
        self.set_window()
        self.run_cli()
        before = self.downloaded()
        self.assertIn(withdrawn, before)

        self.withdrawn[withdrawn] = {
            "evidence": "manual",
            "observed_at": "2026-07-01T00:00:00Z",
        }
        self.set_window(day=16)
        _, result = self.run_cli()
        self.assertEqual("unchanged", result["status"])
        self.assertEqual(before - {withdrawn}, self.downloaded())
        # A source can spell a UUID in upper case.
        mixed = "abcdef12-0000-4000-8000-000000000001"
        self.withdrawn[mixed] = self.withdrawn[withdrawn]
        self.set_window(day=17)
        with patch.object(
            refresh_export.export,
            "read_records",
            return_value=[{"id": mixed.upper()}],
        ):
            self.run_cli()
        self.assertEqual(set(), self.downloaded())

    def test_manual_withdrawal_after_failed_final_write(self):
        self.set_window()
        self.run_cli()
        journal = self.state()
        journal["pending"] = journal["active"]
        journal["active"] = journal.pop("previous")
        (self.root / record.STATE).write_text(json.dumps(journal))
        key = self.rows[0]["id"]
        with self.assertRaises(record.SlotPendingError):
            watchdog.run(self.cfg, watchdog.RESTORE, key)
        with (
            patch.object(watchdog, "time", self.time),
            patch.object(watchdog, "publish") as publish,
        ):
            result = watchdog.run(self.cfg, watchdog.WITHDRAW, key)
        self.assertEqual("withdrawn", result["status"])
        self.assertEqual("manual", publish.call_args.args[3][key]["evidence"])
        self.assertEqual(journal, self.state())

    def pending_switch(self):
        self.withdraw_first()
        self.run_cli()
        journal = self.state()
        journal["pending"] = journal["active"]
        journal["active"] = journal.pop("previous")
        journal["active"]["fetched_at"] = self.wall.timestamp()
        (self.root / record.STATE).write_bytes(canonical_json(journal))
        return journal

    def test_hourly_additions_on_either_side_of_a_pending_switch(self):
        journal = self.pending_switch()
        first, second = self.rows[:2]
        names = {row["name"] for row in self.rows} - {second["name"]}
        for side in ("active", "pending"):
            with self.subTest(side=side):
                self.routed = journal[side]["slot"]
                with (
                    patch.object(watchdog, "time", self.time),
                    patch.object(watchdog.withdrawals, "time", self.time),
                    patch.object(
                        visibility, "public_names", return_value=names
                    ),
                    patch.object(
                        visibility,
                        "dataset_state",
                        side_effect=["private", "public"],
                    ),
                    patch.object(watchdog, "publish") as publish,
                ):
                    result = watchdog.run(self.cfg, watchdog.CHECK)
                self.assertEqual("incomplete", result["status"])
                # Exit 1 alone would stop somebody who finishes the refresh.
                self.assertEqual("slot_pending", result["reason"])
                self.assertIn("Finish it", result["next_step"])
                self.assertIsNone(publish.call_args.kwargs["checked_at"])
                self.assertEqual(1, result["waiting_for_refresh"])
                listed = publish.call_args.args[3]
                self.assertEqual({first["id"], second["id"]}, listed.keys())
                self.assertEqual("private", listed[second["id"]]["evidence"])
                self.assertEqual(journal, self.state())
                with self.assertRaises(record.SlotPendingError):
                    watchdog.run(self.cfg, watchdog.RESTORE, first["id"])

    def test_hourly_check_refuses_different_lists_on_either_route(self):
        journal = self.pending_switch()
        pod = self.standbys[record.API]["spec"]["template"]["spec"]
        for item in pod["volumes"]:
            if item["name"] == "eligibility":
                item["configMap"]["name"] = "old-list"
        with patch.object(watchdog, "publish") as publish:
            for side in ("active", "pending"):
                self.routed = journal[side]["slot"]
                with self.assertRaisesRegex(ValueError, "verification_failed"):
                    watchdog.run(self.cfg, watchdog.CHECK)
            publish.assert_not_called()

    def test_hourly_check_before_the_pending_deployment_exists(self):
        journal = self.pending_switch()
        self.routed = journal["active"]["slot"]
        del self.standbys[record.name(journal["pending"]["slot"])]
        self.check_return(True, waiting=1, status="incomplete")

    def test_rollback_refuses_a_different_withdrawal_list(self):
        journal = self.pending_switch()
        self.routed = journal["pending"]["slot"]
        pod = self.standbys[record.API]["spec"]["template"]["spec"]
        [volume] = [
            item for item in pod["volumes"] if item["name"] == "eligibility"
        ]
        volume["configMap"]["name"] = "old-list"
        with self.assertRaisesRegex(ValueError, "verification_failed"):
            self.run_window(rollback=True)
        self.assertEqual(journal["pending"]["slot"], self.routed)
        self.assertEqual(journal, self.state())

    def test_hourly_check_covers_a_dataset_only_in_the_rollback_slot(self):
        removed = self.rows.pop()
        with patch.object(visibility, "dataset_state", return_value="private"):
            journal = self.pending_switch()
        # A dataset that only left the site's filter that night isn't listed.
        del self.withdrawn[removed["id"]]
        self.routed = journal["pending"]["slot"]
        names = {row["name"] for row in self.rows}
        data = {
            eligibility.CHECKED_AT: "123",
            eligibility.FILE_NAME: eligibility.encode(
                1, self.withdrawn
            ).decode(),
        }
        configmap = {
            "metadata": {
                "name": "eligibility-fixture",
                "uid": "uid",
                "resourceVersion": "1",
            },
            "data": data,
        }
        call = self.cluster.call

        def patch_list(verb, kind, *args, **options):
            if kind != "configmap":
                return call(verb, kind, *args, **options)
            if verb == "get":
                return configmap
            with self.assertRaises(BlockingIOError):
                with private_io.locked_directory(self.root):
                    self.fail("The hourly check lost its lock")
            for item in options["body"]:
                if item["op"] != "test":
                    data[item["path"].split("/")[-1]] = item["value"]
            self.withdrawn = eligibility.parse(
                data[eligibility.FILE_NAME].encode()
            ).datasets
            return None

        with (
            patch.object(self.cluster, "call", patch_list),
            patch.object(watchdog, "time", self.time),
            patch.object(watchdog.withdrawals, "time", self.time),
            patch.object(visibility, "public_names", return_value=names),
            patch.object(
                visibility, "dataset_state", side_effect=["private", "public"]
            ),
        ):
            result = watchdog.run(self.cfg, watchdog.CHECK)
        self.assertEqual("incomplete", result["status"])
        self.assertEqual("123", data[eligibility.CHECKED_AT])
        listed = eligibility.parse(data[eligibility.FILE_NAME].encode())
        self.assertEqual({self.rows[0]["id"], removed["id"]}, listed.ids)
        self.assertFalse(refresh_export.offered(self.root).exists())
        self.assertEqual(journal, self.state())
        self.assertEqual(
            "rolled_back", refresh.run(self.cfg, rollback=True)["status"]
        )
        self.assertEqual(journal["active"]["slot"], self.routed)
        self.assertIn(removed["id"], self.seed.documents)
        self.assertIn(removed["id"], self.withdrawn)
        refresh_export.replace_outdated(self.root / "config.json")
        self.assertNotIn(removed["id"], self.downloaded())

    def test_pending_return_keeps_the_old_description_hidden(self):
        self.withdraw_first()
        key = self.rows[0]["id"]
        self.rows[0]["notes"] = "New public description"
        self.assertEqual("refreshed", self.run_cli()[1]["status"])
        journal = self.state()
        journal.update(pending=journal["previous"], returning=1)
        (self.root / record.STATE).write_bytes(canonical_json(journal))
        old = journal["pending"]
        catalog = CatalogBundle.load(
            Path(old["bundle_path"]),
            expected_manifest_sha256=old["manifest"],
        )
        self.assertEqual(
            "Public dataset metadata", catalog.by_id[key]["notes"]
        )
        for side in ("active", "pending"):
            with self.subTest(side=side):
                self.routed = journal[side]["slot"]
                self.check_return(True, waiting=1, status="incomplete")
                self.assertEqual(journal, self.state())
        self.assertEqual(
            "rolled_back", refresh.run(self.cfg, rollback=True)["status"]
        )
        self.check_return(True, waiting=1)
        self.assertEqual(
            "restored", self.run_cli("--use-previous")[1]["status"]
        )
        self.assertEqual(old["slot"], self.routed)
        self.assertNotIn(key, self.downloaded())

    def test_retirement_waits_for_the_index_to_disappear(self):
        self.run_window()
        self.extent(EXTENT_A)
        self.run_window(day=16)
        old = self.state()["previous"]
        self.extent(EXTENT_B)
        index = refresh_preflight.catalog_index_name(old)
        real = self.opensearch

        def acknowledge_only(client, method, path, *args, **options):
            if method == "DELETE" and path == "/" + index:
                return 200, {"acknowledged": False}
            return real(client, method, path, *args, **options)

        with (
            patch.object(
                transport.OpenSearchClient, "request", acknowledge_only
            ),
            self.assertRaises(ValueError),
        ):
            self.run_window(day=17)
        self.assertEqual(old, self.state()["retiring"])
        self.assertIn(index, self.indexes)
        self.assertEqual("already_started", self.run_window(day=17)["reason"])
        self.assertNotIn(index, self.indexes)
        self.assertNotIn("retiring", self.state())

    def test_visibility_requires_the_routed_catalog(self):
        self.cluster.deadline = self.tick + 60

        with private_io.locked_directory(self.root) as fd:
            for field, answer in (
                ("endpoints", []),
                (
                    "get",
                    {
                        "metadata": {"uid": "fixture"},
                        "spec": {"selector": {record.SLOT: "other"}},
                    },
                ),
            ):
                with patch.object(self.cluster, field, return_value=answer):
                    with self.assertRaises(ValueError):
                        watchdog.routed_inputs(self.cluster, self.cfg, fd)
            active = watchdog.routed_inputs(self.cluster, self.cfg, fd).active
        with self.assertRaises(ValueError):
            watchdog.catalog_datasets({**active, "bundle_id": "other"})

    def test_download_refuses_unverified_catalog_or_partial_mount(self):
        self.set_window()
        self.run_cli()
        module = refresh_export
        file = module.offered(self.root)
        config = self.root / "config.json"
        spec = self.standbys[record.name(self.routed)]["spec"]
        mount = spec["template"]["spec"]["containers"][0]["volumeMounts"][0]
        for change in (
            {"readOnly": False},
            {"subPathExpr": "old"},
            {"mountPath": "/wrong"},
            {},
        ):
            self.assertTrue(file.exists())
            if not change:
                self.manifests[self.routed] = "a" * 64
            original = mount.copy()
            mount.update(change)
            with redirect_stderr(StringIO()):
                module.replace_outdated(config)
            self.assertFalse(file.exists())
            mount.clear()
            mount.update(original)
            if change:
                module.replace_outdated(config)

    def test_the_hourly_check_replaces_only_an_outdated_file(self):
        module = refresh_export
        self.set_window()
        self.run_cli()
        config, file = self.root / "config.json", module.offered(self.root)

        def replaced():
            before = file.stat().st_ino, file.stat().st_mtime_ns
            module.replace_outdated(config)
            return before != (file.stat().st_ino, file.stat().st_mtime_ns)

        self.assertFalse(replaced())
        # An older release changed the list and knew nothing of the file.
        withdrawn = self.rows[0]["id"]
        self.withdrawn[withdrawn] = {
            "evidence": "manual",
            "observed_at": "2026-07-01T00:00:00Z",
        }
        self.assertTrue(replaced())
        self.assertNotIn(withdrawn, self.downloaded())
        self.assertFalse(replaced())
        # A refresh switched the catalog and stopped before it wrote the file.
        self.extent(EXTENT_A)
        self.assertEqual("refreshed", self.run_window(day=16)["status"])
        self.assertTrue(replaced())
        self.assertFalse(replaced())
        # It stopped between the switch and the record of it.
        state = self.state()
        state["pending"] = state["active"]
        (self.root / record.STATE).write_text(json.dumps(state))
        with redirect_stderr(StringIO()) as stderr:
            module.replace_outdated(config)
        self.assertFalse(file.exists())
        self.assertIn("k3s_refresh_catalog_file_failed", stderr.getvalue())

    def test_busy_export_leaves_the_download_and_alarm_alone(self):
        self.set_window()
        self.run_cli()
        path = refresh_export.offered(self.root)
        before = path.read_bytes()
        with (
            private_io.locked_directory(self.root),
            patch.object(refresh_status, "record_download") as alarm,
            redirect_stderr(StringIO()) as stderr,
        ):
            refresh_export.replace_outdated(self.root / "config.json")
        self.assertEqual(before, path.read_bytes())
        alarm.assert_not_called()
        self.assertEqual("", stderr.getvalue())

    def test_export_failure_removes_the_file_before_releasing_the_lock(self):
        self.set_window()
        self.run_cli()
        path = refresh_export.offered(self.root)
        original = Path.unlink

        def remove(file, **kwargs):
            if file == path:
                with self.assertRaises(BlockingIOError):
                    with private_io.locked_directory(self.root):
                        pass
            original(file, **kwargs)

        with (
            patch.object(Path, "unlink", remove),
            patch.object(watchdog, "routed_inputs", side_effect=OSError),
            redirect_stderr(StringIO()),
        ):
            refresh_export.replace_outdated(self.root / "config.json")
        self.assertFalse(path.exists())

    def test_an_outdated_download_is_gone_before_export_begins(self):
        self.set_window()
        self.run_cli()
        module = refresh_export
        file = module.offered(self.root)
        file.with_name("made-from").unlink()
        original = module.export.export

        def export(*args, **kwargs):
            self.assertFalse(file.exists())
            return original(*args, **kwargs)

        with patch.object(module.export, "export", side_effect=export):
            with private_io.locked_directory(self.root) as fd:
                module._write(self.cfg, fd, keep_current=True)
        self.assertTrue(file.exists())

    def test_the_download_includes_the_text_of_public_files(self):
        self.set_window()
        module = refresh_export
        record = self.rows[0]
        record["resources"] = [{"id": "file"}]
        self.run_cli()
        with (
            patch.object(module.export, "read_records", return_value=[record]),
            patch.object(
                module.export,
                "read_contents",
                return_value=[
                    ("PDF", None, None, "Water", record["id"], "file")
                ],
            ),
        ):
            with private_io.locked_directory(self.root) as fd:
                module._write(self.cfg, fd, keep_current=False)
        with (
            gzip.open(module.offered(self.root)) as stream,
            closing(sqlite3.connect(":memory:")) as db,
        ):
            db.deserialize(stream.read())
            self.assertEqual(
                [("Water",)],
                db.execute("SELECT text FROM file_contents").fetchall(),
            )

    def test_same_filename_keeps_only_the_public_datasets_columns(self):
        self.set_window()
        removed, kept = self.rows[:2]
        for row, key in ((removed, "old"), (kept, "new")):
            row["resources"] = [
                {"id": key, "name": "data.csv", "format": "CSV"}
            ]
        self.run_cli()
        self.withdrawn[removed["id"]] = {
            "evidence": "manual",
            "observed_at": "2026-07-01T00:00:00Z",
        }
        contents = saved_contents(
            self.root,
            (removed["id"], "old", "CSV", ["depth"], ""),
            (kept["id"], "new", "CSV", ["station", "rainfall"], ""),
        )
        module = refresh_export
        with (
            patch.object(
                module.export, "read_records", return_value=[removed, kept]
            ),
            patch.object(
                module.export, "read_contents", return_value=contents
            ),
            private_io.locked_directory(self.root) as fd,
        ):
            module._write(self.cfg, fd, keep_current=False)

        self.assertEqual({kept["id"]}, self.downloaded())
        with gzip.open(module.offered(self.root)) as packed:
            (self.root / "catalog.sqlite").write_bytes(packed.read())
        program = (
            module.repository_root()
            / "skills/ckan-catalog/previous/catalog.py"
        )

        def read(*args):
            return json.loads(
                subprocess.check_output(
                    [sys.executable, "-I", "-B", program, *args, "--json"],
                    cwd=self.root,
                    timeout=30,
                )
            )

        [result] = read("search")["items"]
        item = read("show", result["ref"])
        self.assertEqual(kept["id"], item["id"])
        [file] = item["files"]
        self.assertEqual("data.csv", file["name"])
        self.assertEqual(["station", "rainfall"], file["columns_seen"])

    def test_download_is_synced_after_the_trailer_and_before_publication(self):
        self.set_window()
        self.run_cli()
        file = refresh_export.offered(self.root)
        events = []
        sync, replace_file = os.fsync, Path.replace

        def flush(fd):
            info = os.fstat(fd)
            if os.path.samestat(info, file.parent.stat()):
                self.assertTrue(file.exists())
                events.append("folder")
            elif os.path.samestat(info, file.with_suffix(".part").stat()):
                gzip.decompress(file.with_suffix(".part").read_bytes())
                events.append("archive")
            sync(fd)

        def publish(path, target):
            if target == file:
                events.append("rename")
            return replace_file(path, target)

        with (
            private_io.locked_directory(self.root) as fd,
            patch.object(os, "fsync", flush),
            patch.object(Path, "replace", publish),
        ):
            refresh_export._write(self.cfg, fd, keep_current=False)
        self.assertEqual(["archive", "rename", "folder"], events)

    def test_failed_gzip_trailer_keeps_the_old_download(self):
        self.set_window()
        self.run_cli()
        file = refresh_export.offered(self.root)
        before = file.read_bytes()
        close = gzip.GzipFile.close

        def fail_at_end(packed):
            output = packed.fileobj
            if output is None or output.name != str(file.with_suffix(".part")):
                close(packed)
                return
            write = output.write
            size = packed.size.to_bytes(4, "little")

            def write_trailer(data):
                if data == size:
                    raise OSError("trailer write failed")
                return write(data)

            with patch.object(output, "write", write_trailer):
                close(packed)

        with (
            private_io.locked_directory(self.root) as fd,
            patch.object(gzip.GzipFile, "close", fail_at_end),
            self.assertRaisesRegex(OSError, "trailer write failed"),
        ):
            refresh_export._write(self.cfg, fd, keep_current=False)
        self.assertEqual(before, file.read_bytes())

    def test_remove_download_before_writing_the_withdrawal_record(self):
        self.set_window()
        self.run_cli()
        module = refresh_export
        file = module.offered(self.root)
        record = file.with_name("made-from")
        original = Path.write_bytes

        def interrupt(path, data):
            if path == record:
                self.assertFalse(file.exists())
                raise OSError()
            return original(path, data)

        with (
            patch.object(Path, "write_bytes", interrupt),
            self.assertRaises(OSError),
        ):
            with private_io.locked_directory(self.root) as fd:
                module._write(self.cfg, fd, keep_current=False)
        self.assertFalse(file.exists())

    def test_a_late_refresh_leaves_no_time_for_the_file(self):
        module = refresh_export
        config = self.root / "config"
        config.write_text(json.dumps({"root": str(self.root)}))
        older = module.offered(self.root)
        older.parent.mkdir(parents=True)
        older.touch()
        self.set_window(minute=74)
        self.wall -= timedelta(seconds=1)

        def read_slowly(content):
            self.wall += timedelta(seconds=1)
            return json.loads(content)

        with (
            patch.object(module, "_write") as write_file,
            patch.object(module, "strict_json", side_effect=read_slowly),
            redirect_stderr(StringIO()) as stderr,
        ):
            module.write(config, {"status": "refreshed"})
            write_file.assert_not_called()
            self.assertFalse(older.exists())
            self.wall -= timedelta(seconds=2)
            module.write(config, {"status": "refreshed"})
            self.wall += timedelta(hours=1)
            module.replace_outdated(config)
        self.assertEqual(2, write_file.call_count)
        self.assertEqual(
            "k3s_refresh_catalog_file_failed TimeoutError\n",
            stderr.getvalue(),
        )

    def test_an_unreadable_withdrawal_list_writes_no_file(self):
        self.use_patch(eligibility, "parse", side_effect=ValueError)
        self.set_window()
        with redirect_stderr(StringIO()) as stderr:
            code, result = self.run_cli()
        self.assertEqual((0, "refreshed"), (code, result["status"]))
        offered = refresh_export.offered(self.root)
        self.assertFalse(offered.exists())
        self.assertIn("k3s_refresh_catalog_file_failed", stderr.getvalue())

    def test_a_failed_catalog_file_keeps_the_refresh_result(self):
        exporter = refresh_export.export
        original = exporter.export
        self.use_patch(exporter, "export", side_effect=OSError)
        self.set_window()
        stderr = StringIO()
        with redirect_stderr(stderr):
            code, result = self.run_cli("--record-scheduled-result")
        self.assertEqual((0, "refreshed"), (code, result["status"]))
        record = json.loads((self.root / "last-run.json").read_bytes())
        self.assertEqual("refreshed", record["status"])
        with patch.object(
            refresh_status, "STATUS_FILE", self.root / "last-run.json"
        ):
            self.assertEqual(
                "refresh_catalog_file_failed", refresh_status.check()
            )
            since = refresh_status.last_refresh()["download_failed_since"]
            self.advance(3600)
            with redirect_stderr(StringIO()):
                refresh_export.replace_outdated(self.root / "config.json")
            self.assertEqual(
                since, refresh_status.last_refresh()["download_failed_since"]
            )
            exporter.export.side_effect = original
            refresh_export.replace_outdated(self.root / "config.json")
            self.assertTrue(refresh_export.offered(self.root).exists())
            self.assertEqual("ok", refresh_status.check())
        self.assertEqual(
            "k3s_refresh_catalog_file_failed OSError\n", stderr.getvalue()
        )

    def test_capacity_receipt_precedes_first_kubectl_mutation(self):
        kube = self.use_candidate_rollout(ready_after=1)
        evaluation_call = self.use_patch(
            capacity,
            "evaluate_capacity",
            wraps=capacity.evaluate_capacity,
        )
        events = Mock()
        events.attach_mock(kube, "kubectl")
        events.attach_mock(evaluation_call, "capacity")
        self.set_window()
        code, report = self.run_cli()

        writes = {"create", "delete", "patch", "scale"}
        first_mutation = next(
            i
            for i, event in enumerate(events.mock_calls)
            if event[0] == "kubectl" and event.args[0][5] in writes
        )
        evaluation = next(
            i
            for i, event in enumerate(events.mock_calls)
            if event[0] == "capacity"
        )
        self.assertLess(evaluation, first_mutation)
        self.assertEqual((0, "refreshed"), (code, report["status"]))
        self.assertEqual(CAPACITY, report["capacity"])
        evaluation_call.assert_called_once()
        _, _, namespace, planned, live = evaluation_call.call_args.args
        deployment = record.name(self.routed)
        self.assertEqual(record.NAMESPACE, namespace)
        self.assertEqual({record.API: self.standbys[record.API]}, live)
        self.assertEqual(
            {deployment: self.standbys[deployment]["spec"]}, planned
        )

    def test_capacity_refusal_leaves_route_and_workloads_untouched(self):
        self.assertEqual("refreshed", self.run_window()["status"])
        self.standbys[record.API]["spec"]["replicas"] = 0
        self.extent(EXTENT_A)
        self.assertEqual("refreshed", self.run_window(day=16)["status"])
        active = self.routed
        previous = self.state()["previous"]
        self.standbys[record.name(active)]["spec"]["strategy"] = {
            "type": "Recreate"
        }
        self.extent(EXTENT_B)
        # The standby doesn't count, because it goes before the candidate.
        self.allocatable["cpu"] = "4500m"
        kube = self.use_candidate_rollout(ready_after=1)
        self.set_window(day=17)
        code, report = self.run_cli()

        self.assertEqual(
            (0, "deferred", "scheduler_capacity"),
            (code, report["status"], report["reason"]),
        )
        self.assertEqual(
            {
                **CAPACITY,
                "free_cpu_m": 2000,
                "free_memory_mi": 7424,
                "free_gpu": 3,
            },
            report["capacity"],
        )
        self.assertEqual(
            {"get"}, {event.args[0][5] for event in kube.call_args_list}
        )
        self.assertEqual(active, self.routed)
        self.assertNotIn("pending", self.state())
        self.assertEqual(previous, self.state()["previous"])

        self.allocatable["cpu"] = "10"
        self.assertEqual("refreshed", self.run_window(day=18)["status"])

    def test_every_night_fits_on_a_host_with_room_for_two_apis(self):
        self.allocatable["cpu"] = "4600m"
        self.assertEqual("refreshed", self.run_window(day=15)["status"])
        self.extent(EXTENT_A)
        result = self.run_window(day=16)
        self.assertEqual("scheduler_capacity", result["reason"])

        # A release stops the first API, which belongs to Helm.
        self.standbys[record.API]["spec"]["replicas"] = 0
        for day, extent in enumerate((EXTENT_A, EXTENT_B) * 2, start=17):
            with self.subTest(day=day):
                self.extent(extent)
                self.assertEqual(
                    "refreshed", self.run_window(day=day)["status"]
                )
                self.assertEqual(2, sum(self.replicas.values()))

    def test_the_nights_after_a_release_that_stopped_the_standby(self):
        self.allocatable["cpu"] = "4600m"
        self.assertEqual("refreshed", self.run_window(day=15)["status"])
        self.standbys[record.API]["spec"]["replicas"] = 0
        self.extent(EXTENT_A)
        self.assertEqual("refreshed", self.run_window(day=16)["status"])
        standby = record.name(self.state()["previous"]["slot"])
        self.standbys[standby]["spec"]["replicas"] = 0
        for day, extent in ((17, EXTENT_B), (18, EXTENT_A)):
            self.extent(extent)
            result = self.run_window(day=day)
            self.assertEqual("refreshed", result["status"])
            self.assertNotIn(standby, self.standbys)
            self.assertEqual(2, sum(self.replicas.values()))

    def test_capacity_read_errors_leave_the_routed_refresh_untouched(self):
        self.assertEqual("refreshed", self.run_window()["status"])
        active = self.routed
        state_path = self.root / record.STATE
        recorded = state_path.read_bytes()
        kube = self.use_candidate_rollout(ready_after=1)
        run_kubectl = kube.side_effect
        self.set_window(day=16)
        forbidden = subprocess.CalledProcessError(
            1, ["kubectl", "fixture-argument"], stderr=b"Forbidden"
        )
        errors = (
            ("nodes", forbidden),
            ("pods", forbidden),
            ("pods", subprocess.TimeoutExpired("api.example.test", 35)),
            ("deployments", OSError("api.example.test")),
        )

        for kind, error in errors:
            with self.subTest(kind=kind, exception=type(error).__name__):
                kube.reset_mock()

                def fail_read(command, *, kind=kind, error=error, **options):
                    if command[5:7] == ["get", kind]:
                        raise error
                    return run_kubectl(command, **options)

                kube.side_effect = fail_read
                stderr = StringIO()
                with (
                    patch.object(sync, "sync") as source,
                    redirect_stderr(stderr),
                ):
                    code, report = self.run_cli()
                source.assert_not_called()
                self.assertEqual("", stderr.getvalue())
                self.assertEqual(
                    (
                        1,
                        {
                            "status": "scheduler_capacity_unavailable",
                            "stage": "scheduler_capacity",
                            "exception": type(error).__name__,
                            "idle_api": "skipped",
                        },
                    ),
                    (code, report),
                )
                self.assertEqual(
                    {"get"},
                    {event.args[0][5] for event in kube.call_args_list},
                )
                self.assertEqual(recorded, state_path.read_bytes())
                self.assertEqual(active, self.routed)

    def test_review_anomaly_pauses_before_creating_a_candidate(self):
        def flagged_sync(*args, **kwargs):
            report = self.sync_bundle(*args, **kwargs)
            report["diff"]["review_reasons"].append(
                "dataset_count_more_than_doubled"
            )
            return report

        self.withdraw_first()
        with patch.object(sync, "sync", side_effect=flagged_sync):
            code, report = self.run_cli()
        self.assertEqual(1, code)
        self.assertEqual("paused", report["status"])
        self.assertEqual("refresh_count_anomaly", report["reason"])
        self.assertEqual(1, report["diff"]["changed"])
        self.assert_rolled_back()
        self.assertEqual([], self.patches)
        self.assertEqual({self.seed.index: self.seed}, self.indexes)
        self.check_return(True, waiting=1)

    def test_an_embedding_image_without_a_digest_writes_nothing(self):
        self.set_window()
        with (
            patch(f"{__name__}.EMBEDDING_IMAGE", "ollama:latest"),
            patch.object(build_index, "build") as build,
        ):
            code, report = self.run_cli()
        self.assertEqual((1, "stage_candidate"), (code, report["stage"]))
        build.assert_not_called()
        self.assertEqual("seed", self.routed)

    def test_a_record_that_is_too_large_is_left_out_and_named(self):
        self.rows[0]["notes"] = "x" * MAX_LINE_BYTES
        lookup = self.use_patch(visibility, "dataset_state")
        self.set_window()
        _, result = self.run_cli()
        self.assertEqual("refreshed", result["status"])
        lookup.assert_not_called()
        self.assertEqual([self.rows[0]["id"]], result["oversized_record_ids"])
        self.assertEqual(
            len(self.rows) - 1, self.state()["active"]["documents"]
        )

    def test_bulk_failure_details_stay_in_the_private_run_report(self):
        original = RecordingIndex.bulk
        failed = []

        def reject(index, payload):
            _, response = original(index, payload)
            item = response["items"][-1]["create"]
            item.update(
                status=400,
                error={
                    "type": "mapper_parsing_exception",
                    "reason": "private text",
                },
            )
            del item["result"]
            failed.append(item["_id"])
            return 200, {**response, "errors": True}

        self.set_window()
        with patch.object(RecordingIndex, "bulk", reject):
            code, result = self.run_cli("--record-scheduled-result")
        self.assertEqual((1, "failed"), (code, result["status"]))
        self.assertEqual("stage_candidate", result["stage"])
        self.assertEqual(
            [
                {
                    "dataset_id": failed[0],
                    "status": 400,
                    "type": "mapper_parsing_exception",
                }
            ],
            result["bulk_failures"],
        )
        self.assertNotIn("private text", json.dumps(result))
        public = (self.root / "last-run.json").read_text()
        self.assertNotIn("bulk_failures", public)
        self.assertNotIn(failed[0], public)
        self.assertFalse(self.patches)

    def test_write_block_readback_refusal_keeps_candidate_unrouted(self):
        self.block_candidate_writes = False
        self.set_window()
        code, report = self.run_cli()
        self.assertEqual(1, code)
        self.assertEqual(
            {
                "status": "failed",
                "reason": "k3s_refresh_blocked",
                "stage": "stage_candidate",
                "exception": "CatalogBuildError",
                "error_code": "catalog_index_write_block_unverified",
                "idle_api": "ok",
                "capacity": CAPACITY,
            },
            report,
        )
        self.assert_rolled_back()
        self.assertEqual([], self.patches)
        self.assertEqual({"seed"}, self.manifests.keys())
        self.assertEqual("seed", self.routed)

    def test_recovers_journal_with_incumbent_still_routed(self):
        # Simulate interruption after the pending write, before a forward
        # patch. Recovery must still update the selector to fence queued work.
        with (
            patch.object(
                refresh_candidate, "deploy", side_effect=TimeoutError
            ),
            patch.object(
                recovery, "retain_candidate", side_effect=InterruptedError
            ),
            self.assertRaises(InterruptedError),
        ):
            self.run_window()
        candidate = self.state()["pending"]
        self.assertEqual("seed", self.routed)
        self.assertEqual([], self.patches)
        with self.assertRaisesRegex(ValueError, "^k3s_refresh_slot_pending$"):
            self.run_window()
        self.assertEqual(
            {"status": "rolled_back"}, self.run_window(rollback=True)
        )
        self.assert_rolled_back()
        self.assertEqual(["seed"], self.patches)
        self.assertEqual(candidate, self.state()["previous"])
        self.assertNotIn(candidate["slot"], self.replicas)

    def test_recovers_journal_with_candidate_already_routed(self):
        # Simulate interruption after the forward patch, before completion
        # could be durably recorded.
        self.reject_routed = True
        with (
            patch.object(recovery, "recover", side_effect=InterruptedError),
            self.assertRaises(InterruptedError),
        ):
            self.run_window()
        candidate = self.state()["pending"]
        self.assertEqual(candidate["slot"], self.routed)
        self.standbys[record.API]["spec"]["replicas"] = 0
        with self.no_api_start(), self.assertRaises(TimeoutError):
            self.run_window(rollback=True)
        self.assertEqual(1, self.replicas["seed"])
        self.assertEqual([candidate["slot"]], self.patches)

        self.set_window()
        self.assertEqual(
            (0, {"status": "rolled_back", "idle_api": "ok"}),
            self.run_cli("--rollback"),
        )
        self.assert_rolled_back()
        self.assertEqual([candidate["slot"], "seed"], self.patches)
        self.assertIn((SEED_POD_IP, "seed", "/readyz"), self.probes[-3:])
        # The answer can get lost, so somebody types the command again.
        journal, asked = self.state(), len(self.probes)
        code, report = self.run_cli("--rollback")
        self.assertEqual((0, "nothing_pending"), (code, report["status"]))
        self.assertEqual(journal, self.state())
        self.assertGreater(len(self.probes), asked)
        self.assertEqual(candidate, self.state()["previous"])
        self.assertEqual(0, self.replicas[candidate["slot"]])

    def test_routed_incumbent_manifest_refuses_promotion(self):
        self.wrong_manifest = True
        with self.assertRaises(TimeoutError):
            self.run_window()
        candidate_slot, _ = self.patches
        self.assertIn((SERVICE_IP, candidate_slot, "/v1/version"), self.probes)
        self.assert_rolled_back()

    def test_candidate_readiness_retries_a_503_before_switching(self):
        self.candidate_status.side_effect = [503, 200, 200]
        report = self.run_window()
        self.assertEqual("refreshed", report["status"])
        self.assertEqual(
            [call(30), call(30), call(30)],
            self.candidate_status.call_args_list,
        )
        self.assertEqual([call(3), call(4197)], self.time.sleep.call_args_list)
        self.assertEqual([self.routed], self.patches)

    def test_candidate_readiness_exhausts_prepare_budget(self):
        self.candidate_status.return_value = 503

        def late_deploy(*args, **kwargs):
            self.deploy(*args, **kwargs)
            self.advance(65 * 60 - 7)

        self.set_window()
        with patch.object(
            refresh_candidate, "deploy", side_effect=late_deploy
        ):
            code, report = self.run_cli()

        self.assertEqual(0, code)
        self.assertEqual(
            {
                "status": "deferred",
                "reason": "prepare_deadline",
                "stage": "candidate_readiness",
                "idle_api": "ok",
                "capacity": CAPACITY,
                "seconds": {
                    "deploy_candidate": 65 * 60 - 7,
                    "candidate_readiness": 7,
                },
            },
            report,
        )
        self.assertEqual(
            [call(7), call(4), call(1)], self.candidate_status.call_args_list
        )
        self.assertEqual(
            [call(3), call(3), call(1)], self.time.sleep.call_args_list
        )
        self.assertEqual([], self.patches)
        self.assert_rolled_back()
        standby = self.state()["previous"]
        self.assertIn(standby["slot"], self.manifests)
        self.assertEqual(
            {"status": "skipped", "reason": "already_started"},
            self.run_window(),
        )

    def test_slow_sync_defers_without_a_candidate(self):
        def slow_sync(*args, **kwargs):
            report = self.sync_bundle(*args, **kwargs)
            self.advance(65 * 60)
            return report

        with patch.object(sync, "sync", side_effect=slow_sync):
            report = self.run_window()
        self.assertEqual("deferred", report["status"])
        self.assertEqual("prepare_deadline", report["reason"])
        self.assertEqual([], self.patches)
        self.assertEqual({"seed"}, self.manifests.keys())
        self.assertNotIn("pending", self.state())

    def test_vector_checkpoint_defers_with_the_candidate_retained(self):
        with patch.object(
            build_index, "build", return_value={"status": "checkpoint"}
        ):
            report = self.run_window()
        self.assertEqual("deferred", report["status"])
        self.assertEqual("prepare_deadline", report["reason"])
        self.assertEqual("stage_candidate", report["stage"])
        self.assertEqual([], self.patches)
        self.assert_rolled_back()
        self.assertNotEqual("seed", self.state()["previous"]["slot"])

    def test_promotes_candidate_ready_after_30_seconds(self):
        kube = self.use_candidate_rollout(ready_after=40)
        report = self.run_window()
        self.assertEqual("refreshed", report["status"])
        self.assertEqual(self.state()["active"]["slot"], self.routed)
        self.assertEqual([self.routed], self.patches)
        self.assertIn(f"conversation-api-{self.routed}", self.standbys)
        [rollout] = [
            c for c in kube.call_args_list if c.args[0][5] == "rollout"
        ]
        self.assertEqual("--timeout=600s", rollout.args[0][-1])
        self.assertEqual(605, rollout.kwargs["timeout"])

    def test_rollout_uses_remaining_prepare_budget_and_retains_candidate(self):
        kube = self.use_candidate_rollout(ready_after=60, budget=50.75)
        self.set_window()
        self.assertEqual(
            (
                1,
                {
                    "status": "failed",
                    "reason": "k3s_refresh_blocked",
                    "stage": "candidate_readiness",
                    "exception": "CalledProcessError",
                    "kubectl_subcommand": "rollout status",
                    "idle_api": "ok",
                    "capacity": CAPACITY,
                    "seconds": {
                        "deploy_candidate": 3849,
                        "candidate_readiness": 45,
                    },
                },
            ),
            self.run_cli(),
        )
        [rollout] = [
            c for c in kube.call_args_list if c.args[0][5] == "rollout"
        ]
        self.assertEqual("--timeout=45s", rollout.args[0][-1])
        self.assertEqual(50, rollout.kwargs["timeout"])
        self.assertEqual([], self.patches)
        self.assert_rolled_back()
        self.assertEqual("seed", self.routed)
        previous = self.state()["previous"]
        self.assertEqual(
            self.deployed_candidate,
            {key: previous[key] for key in self.deployed_candidate},
        )

    def test_failed_candidate_releases_requests_and_is_retired(self):
        self.use_candidate_rollout(ready_after=60, budget=50.75)
        self.set_window()
        code, _ = self.run_cli()
        self.assertEqual(1, code)
        standby = self.state()["previous"]
        deployment = record.name(standby["slot"])
        self.assertEqual(0, self.standbys[deployment]["spec"]["replicas"])
        self.assertEqual([], self.standby_pods(deployment))
        self.assert_rolled_back()

        kube = self.use_candidate_rollout(ready_after=0)
        self.assertEqual("refreshed", self.run_window(day=16)["status"])
        self.assertNotIn(deployment, self.standbys)
        self.assertFalse((self.root / standby["slot"]).exists())
        deletes = [
            c.args[0][6:8]
            for c in kube.call_args_list
            if c.args[0][5] == "delete"
        ]
        self.assertEqual(
            [
                [kind, deployment]
                for kind in ("deployment", "configmap", "secret")
            ],
            deletes,
        )
        index = refresh_preflight.catalog_index_name(standby)
        self.assertNotIn(index, self.indexes)

    def test_scale_down_failure_is_reported_and_candidate_is_retirable(self):
        self.use_candidate_rollout(ready_after=60, budget=50.75)
        self.scale_error = subprocess.CalledProcessError(1, "fixture patch")
        self.set_window()
        code, report = self.run_cli()
        self.assertEqual(1, code)
        self.assertEqual("candidate_readiness", report["stage"])
        self.assertEqual("rollout status", report["kubectl_subcommand"])
        self.assertEqual(
            "CalledProcessError", report["candidate_scale_down_error"]
        )
        self.assert_rolled_back()
        standby = record.name(self.state()["previous"]["slot"])
        [pod] = self.standby_pods(standby)
        [api] = pod["spec"]["containers"]
        self.assertEqual(
            {"cpu": "2", "memory": "512Mi", "nvidia.com/gpu": "1"},
            api["resources"]["requests"],
        )

        self.use_candidate_rollout(ready_after=0)
        self.assertEqual("refreshed", self.run_window(day=16)["status"])
        self.assertNotIn(standby, self.standbys)

    def test_exhausted_rollout_budget_skips_the_subprocess(self):
        kube = self.use_candidate_rollout(ready_after=40, budget=5.75)
        with self.assertRaisesRegex(TimeoutError, "^k3s_refresh_deadline$"):
            self.run_window()
        self.assertNotIn(
            "rollout", [c.args[0][5] for c in kube.call_args_list]
        )

    def test_expired_prepare_deadline_defers_without_a_rollout(self):
        kube = self.use_candidate_rollout(ready_after=40, budget=0)
        self.assertEqual(
            {
                "status": "deferred",
                "reason": "prepare_deadline",
                "stage": "candidate_readiness",
            },
            self.run_window(),
        )
        self.assertNotIn(
            "rollout", [c.args[0][5] for c in kube.call_args_list]
        )
        self.assertEqual([], self.patches)
        self.assert_rolled_back()
        self.assertEqual(0, self.replicas[self.state()["previous"]["slot"]])

    def test_candidate_manifest_mismatch_fails_before_readiness_retry(self):
        self.wrong_candidate_manifest = True
        self.set_window()
        code, report = self.run_cli()
        self.assertEqual(1, code)
        self.assertEqual(
            "k3s_refresh_verification_failed", report["error_code"]
        )
        self.candidate_status.assert_not_called()
        self.time.sleep.assert_not_called()
        self.assertEqual([], self.patches)
        self.assert_rolled_back()

    def test_missed_promotion_window_keeps_incumbent(self):
        self.time.sleep.side_effect = lambda seconds: self.advance(
            seconds + 180
        )
        report = self.run_window()
        self.assertEqual("deferred", report["status"])
        self.assertEqual("promotion_window_missed", report["reason"])
        self.candidate_status.assert_called_once_with(30)
        self.assertEqual([], self.patches)
        self.assert_rolled_back()

    def test_reverification_fails_before_the_first_route_patch(self):
        self.candidate_status.side_effect = [200, 503]
        with self.assertRaisesRegex(
            refresh_cluster.APIStatusError, "^k3s_refresh_api_status$"
        ):
            self.run_window()
        self.assertEqual(
            [call(30), call(30)], self.candidate_status.call_args_list
        )
        self.assertEqual([], self.patches)
        self.assert_rolled_back()

    def test_a_different_withdrawal_list_during_wait_blocks_the_switch(self):
        def change_list(seconds):
            self.advance(seconds)
            self.withdrawn[self.rows[0]["id"]] = {
                "evidence": "manual",
                "observed_at": "2026-12-15T18:05:00Z",
            }
            slot = self.state()["pending"]["slot"]
            spec = self.standbys[record.name(slot)]["spec"]
            for volume in spec["template"]["spec"]["volumes"]:
                if volume["name"] == "eligibility":
                    volume["configMap"]["name"] = "old-list"

        self.time.sleep.side_effect = change_list
        self.set_window()
        code, result = self.run_cli()
        self.assertEqual((1, "failed"), (code, result["status"]))
        self.assertFalse(self.patches)
        self.assert_rolled_back()

    def test_ready_route_confirms_candidate_and_query_only_access(self):
        self.use_patch(reader.Reader, "_scale", side_effect=AssertionError)

        def wait_with_lock(seconds):
            self.assertEqual([], self.patches)
            self.assertEqual("seed", self.routed)
            self.assertEqual(
                (POD_IP, self.state()["pending"]["slot"], "/readyz"),
                self.probes[-1],
            )
            with (
                self.assertRaises(BlockingIOError),
                private_io.locked_directory(self.root),
            ):
                self.fail("refresh lock released before promotion")
            self.advance(seconds)

        self.time.sleep.side_effect = wait_with_lock
        report = self.run_window()
        self.assertEqual("refreshed", report["status"])
        state = self.state()
        self.assertNotIn("pending", state)
        self.assertEqual("seed", state["previous"]["slot"])
        active = state["active"]
        self.assertEqual(self.routed, active["slot"])
        self.assertEqual(active["bundle_id"], report["bundle_id"])
        deployment = record.name(self.routed)
        pod = self.standbys[deployment]["spec"]["template"]["spec"]
        volumes = {item["name"]: item for item in pod["volumes"]}
        self.assertEqual(
            deployment, volumes["query-credentials"]["secret"]["secretName"]
        )
        self.assertEqual(
            deployment, volumes["query-binding"]["configMap"]["name"]
        )
        self.assertEqual(
            [
                (POD_IP, self.routed, "/v1/version"),
                (POD_IP, self.routed, "/readyz"),
                (SERVICE_IP, self.routed, "/v1/version"),
                (SERVICE_IP, self.routed, "/readyz"),
            ],
            self.probes[-4:],
        )
        active_index = self.indexes[
            refresh_preflight.catalog_index_name(active)
        ]
        self.assertEqual(
            "true",
            active_index.definition["settings"]["index"]["blocks.write"],
        )
        self.assertIn(scoped_query_user(active_index.index), self.users)

    def test_release_preflight_consumes_the_refresh_journal(self):
        def active_slot():
            output = StringIO()
            with redirect_stdout(output):
                status = preflight.main(
                    ["--active-refresh-slot", str(self.root)]
                )
            return status, json.loads(output.getvalue())

        def hold_candidate(seconds):
            self.assertEqual(
                (
                    1,
                    {
                        "status": "blocked",
                        "code": preflight.REFRESH_SLOT_REFUSAL,
                    },
                ),
                active_slot(),
            )
            self.advance(seconds)

        self.time.sleep.side_effect = hold_candidate
        self.assertEqual("refreshed", self.run_window()["status"])
        self.time.sleep.assert_called_once()
        self.assertNotEqual("seed", self.routed)
        self.assertEqual(
            (0, {"status": "ready", "code": "ok", "slot": self.routed}),
            active_slot(),
        )

    def test_rollback_rereads_after_timed_out_forward_commits(self):
        self.race = True
        with self.assertRaises(subprocess.TimeoutExpired):
            self.run_window()
        self.assertEqual([self.delayed, "seed"], self.patches)
        self.assert_rolled_back()

    def test_routed_readiness_failure_rolls_back(self):
        self.use_candidate_rollout(ready_after=0)
        self.reject_routed = True
        with self.assertRaises(TimeoutError):
            self.run_window()
        candidate, _ = self.patches
        self.assertIn((POD_IP, candidate, "/readyz"), self.probes)
        self.assertIn((SERVICE_IP, candidate, "/readyz"), self.probes)
        self.assert_rolled_back()
        standby = self.standbys[record.name(candidate)]
        self.assertEqual(0, standby["spec"]["replicas"])

    def test_failed_candidate_is_retired_before_the_next_candidate(self):
        self.candidate_status.side_effect = [200, 503]
        self.set_window()
        code, report = self.run_cli()
        self.assertEqual((1, "ok"), (code, report["idle_api"]))
        previous = self.state()["previous"]
        self.assertEqual(0, self.replicas[previous["slot"]])
        self.assertIn(
            refresh_preflight.catalog_index_name(previous), self.indexes
        )

        self.candidate_status.side_effect = None
        self.assertEqual("refreshed", self.run_window(day=16)["status"])
        self.assertNotIn(previous["slot"], self.replicas)
        self.assertNotIn(
            refresh_preflight.catalog_index_name(previous), self.indexes
        )

    def test_idle_wait_counts_pods_until_they_exit(self):
        def pod(phase, **metadata):
            return {"metadata": metadata, "status": {"phase": phase}}

        evicted = pod("Failed")
        evicted["status"]["reason"] = "Evicted"
        terminating = pod("Running", deletionTimestamp="2026-12-15T20:00:00Z")
        holding = [
            [pod("Pending")],
            [pod("Running")],
            [terminating],
            [pod("Unknown")],
        ]
        exited = [evicted, pod("Failed"), pod("Succeeded")]
        self.candidate_status.side_effect = [200, 503]
        with (
            patch.object(
                self.cluster, "pods", side_effect=[*holding, exited]
            ) as pods,
            self.assertRaises(refresh_cluster.APIStatusError),
        ):
            self.run_window()
        self.assertEqual(len(holding) + 1, pods.call_count)
        self.assertEqual(
            [call(0.5)] * len(holding),
            self.time.sleep.call_args_list[-len(holding) :],
        )

    def test_promotion_keeps_former_slot_warm_until_next_retirement(self):
        self.assertEqual("refreshed", self.run_window()["status"])
        first = self.routed
        self.standbys[record.API]["spec"]["replicas"] = (
            0  # A release rendered the new slot selector.
        )
        self.extent(EXTENT_A)
        scale = self.use_patch(
            recovery,
            "scale_down_candidate",
            wraps=recovery.scale_down_candidate,
        )
        self.set_window(day=16)
        code, result = self.run_cli()
        self.assertEqual(
            (0, "refreshed", "skipped"),
            (code, result["status"], result["idle_api"]),
        )
        self.assertEqual(first, self.state()["previous"]["slot"])
        self.assertEqual({"seed": 0, first: 1, self.routed: 1}, self.replicas)
        self.extent(EXTENT_B)
        self.assertEqual("refreshed", self.run_window(day=17)["status"])
        self.assertNotIn(first, self.replicas)
        scale.assert_not_called()

    def test_scale_failure_preserves_the_refresh_failure(self):
        self.candidate_status.side_effect = [200, 503]
        error = subprocess.CalledProcessError(
            1, "scale", stderr=b"private command output"
        )

        def refuse_scale(_cluster, slot):
            state = self.state()
            self.assertNotIn("pending", state)
            self.assertEqual(slot, state["previous"]["slot"])
            self.assertTrue(state["previous"]["idle_retry"])
            raise error

        scale = self.use_patch(
            recovery,
            "scale_down_candidate",
            side_effect=refuse_scale,
            wraps=recovery.scale_down_candidate,
        )
        self.set_window()
        stderr = StringIO()
        with redirect_stderr(stderr):
            outcome = self.run_cli()
        self.assertEqual(
            (
                1,
                {
                    "status": "failed",
                    "reason": "k3s_refresh_blocked",
                    "stage": "reverify_candidate",
                    "exception": "APIStatusError",
                    "error_code": "k3s_refresh_api_status",
                    "http_status": 503,
                    "idle_api": "failed",
                    "candidate_scale_down_error": "CalledProcessError",
                    "capacity": CAPACITY,
                    "seconds": {"wait_for_promotion": 70 * 60},
                },
            ),
            outcome,
        )
        self.assertEqual(
            "k3s_refresh_idle_api_failed CalledProcessError\n",
            stderr.getvalue(),
        )
        standby = self.state()["previous"]["slot"]
        self.assertEqual(1, self.replicas[standby])

        scale.side_effect = None
        self.candidate_status.side_effect = None
        self.set_window(day=16)
        stderr = StringIO()
        with redirect_stderr(stderr):
            code, result = self.run_cli()
        self.assertEqual(
            (0, "refreshed", "ok"),
            (code, result["status"], result["idle_api"]),
        )
        self.assertEqual("", stderr.getvalue())
        self.assertEqual(
            [call(self.cluster, standby)] * 2, scale.call_args_list
        )
        self.assertNotIn(standby, self.replicas)

    def fail_scale_retry(self):
        self.candidate_status.side_effect = [200, 503]
        scale = self.use_patch(
            recovery,
            "scale_down_candidate",
            side_effect=TimeoutError,
            wraps=recovery.scale_down_candidate,
        )
        with (
            redirect_stderr(StringIO()),
            self.assertRaises(refresh_cluster.APIStatusError),
        ):
            self.run_window()
        self.candidate_status.side_effect = None
        self.set_window(day=16)
        return scale, self.state()["previous"]["slot"]

    def test_deleted_slot_clears_a_failed_scale_retry(self):
        scale, standby = self.fail_scale_retry()
        stderr = StringIO()
        with redirect_stderr(stderr):
            code, result = self.run_cli()
        self.assertEqual(
            (0, "refreshed", "ok"),
            (code, result["status"], result["idle_api"]),
        )
        self.assertEqual(
            "k3s_refresh_idle_api_failed TimeoutError\n", stderr.getvalue()
        )
        self.assertEqual(
            [call(self.cluster, standby)] * 2, scale.call_args_list
        )
        self.assertNotIn(standby, self.replicas)

    def test_failed_scale_retry_is_reported_while_pods_remain(self):
        scale, standby = self.fail_scale_retry()
        scale.side_effect = None
        running = {"metadata": {}, "status": {"phase": "Running"}}
        with (
            patch.object(self.cluster, "pods", return_value=[running]),
            redirect_stderr(StringIO()),
        ):
            code, result = self.run_cli()
        self.assertEqual(
            (1, "retire_previous", "failed"),
            (code, result["stage"], result["idle_api"]),
        )
        self.assertEqual(standby, self.state()["retiring"]["slot"])
        self.assertNotIn("previous", self.state())

    def test_recipe_bump_builds_slot_and_reuses_vectors(self):
        serving = self.cfg["seed"]
        self.extent(EXTENT_A)
        old_version = identity.RECIPE_VERSION
        with (
            patch.object(identity, "RECIPE_VERSION", old_version + 1),
            patch.object(prepare, "RECIPE_VERSION", old_version + 1),
            patch.object(refresh_candidate, "RECIPE_VERSION", old_version + 1),
            patch.object(build_inputs, "RECIPE_VERSION", old_version + 1),
        ):
            result = self.run_window()
            unchanged = self.run_window(day=16)

        active = self.state()["active"]
        self.assertEqual("refreshed", result["status"])
        self.assertEqual(
            {"added": 0, "missing": 0, "changed": 0}, result["diff"]
        )
        self.assertEqual(len(self.rows), result["reused_documents"])
        self.assertEqual([], self.embedding_inputs)
        self.assertNotEqual(serving["bundle_id"], active["bundle_id"])
        self.assertNotEqual("seed", active["slot"])
        index = self.indexes[refresh_preflight.catalog_index_name(active)]
        self.assertEqual(len(self.rows), len(index.documents))
        self.assertEqual("unchanged", unchanged["status"])

    def test_second_changed_night_keeps_seed_but_cannot_return_to_it(self):
        seed = self.cfg["seed"]
        self.extent(EXTENT_A)
        version = identity.RECIPE_VERSION + 1
        with (
            patch.object(identity, "RECIPE_VERSION", version),
            patch.object(prepare, "RECIPE_VERSION", version),
            patch.object(refresh_candidate, "RECIPE_VERSION", version),
            patch.object(build_inputs, "RECIPE_VERSION", version),
        ):
            self.assertEqual("refreshed", self.run_window()["status"])
            first = self.state()["active"]
            self.assertEqual("seed", self.state()["previous"]["slot"])
            self.extent(EXTENT_B)
            self.assertEqual("refreshed", self.run_window(day=16)["status"])
        self.assertEqual(first, self.state()["previous"])
        self.assertIn(refresh_preflight.catalog_index_name(seed), self.indexes)

    def test_reverted_extent_builds_new_index_without_writing_seed(self):
        self.run_window()
        first = self.state()["active"]
        self.extent(EXTENT_A)
        second = self.run_window(day=16)
        self.assertEqual(len(self.rows), second["reused_documents"])
        restored = self.state()["active"]
        self.assertEqual(self.cfg["seed"]["bundle_id"], restored["bundle_id"])
        self.assertNotEqual(
            self.seed.index, refresh_preflight.catalog_index_name(restored)
        )

        self.extent(EXTENT_B)
        with patch.object(retirement, "retire"):
            self.run_window(day=17)
        state = self.state()
        active = state["active"]
        self.assertEqual(first["bundle_id"], active["bundle_id"])
        self.assertNotEqual(
            refresh_preflight.catalog_index_name(first),
            refresh_preflight.catalog_index_name(active),
        )
        self.assertNotEqual(
            self.seed.index, refresh_preflight.catalog_index_name(active)
        )
        for method, _ in self.seed.calls:
            self.assertNotIn(method, {"PUT", "DELETE"})

        alias = dict(self.cfg["seed"], slot="old-candidate")
        state.update(previous=alias, pending=alias)
        progress = refresh_status.Progress()
        retirement.retire(
            self.cluster, self.cfg, state, lambda: None, progress
        )
        state["previous"] = None
        recovery.recover(
            self.cluster, state, lambda: None, self.seed.index, progress
        )
        self.assertIsNone(state["previous"])
        self.assertNotIn("pending", state)


class UnversionedRecipeRefreshTests(RefreshFixture):
    document_count = 20
    seed_producer = "c" * 64
    record_seed_embedding = False

    def test_unversioned_recipe_reuses_every_vector_in_the_candidate(self):
        self.assertIsNone(self.bundle.recipe_version)
        self.extent(EXTENT_A)
        result = self.run_window()

        self.assertEqual("refreshed", result["status"])
        self.assertEqual(
            {"added": 0, "missing": 0, "changed": 0}, result["diff"]
        )
        self.assertEqual(identity.RECIPE_VERSION, self.bundle.recipe_version)
        self.assertEqual(
            chunks.embedding_identity(self.cfg["embedding"]),
            self.bundle.embedding_identity,
        )
        self.assertNotEqual("seed", self.state()["active"]["slot"])
        self.assertEqual(self.document_count, result["reused_documents"])
        self.assertEqual([], self.embedding_inputs)

    def test_legacy_recipe_recomputes_only_the_changed_embedding_input(self):
        self.extent(EXTENT_A)
        self.rows[0]["title"] = "Revised dataset title"
        result = self.run_window()

        self.assertEqual("refreshed", result["status"])
        self.assertEqual(self.document_count - 1, result["reused_documents"])
        changed = self.bundle.documents[0]
        self.assertEqual(self.rows[0]["id"], changed["dataset_id"])
        self.assertEqual(
            [embedding.document_text(changed["title"], changed["content"])],
            self.embedding_inputs,
        )

    @patch.object(build_index, "ALWAYS_ALLOWED", 0)
    def test_unversioned_recipe_refuses_recomputation_above_five_percent(self):
        self.extent(EXTENT_A)
        self.rows[0]["title"] = "Revised first title"
        self.rows[1]["notes"] = "Revised second dataset notes"
        with self.assertRaisesRegex(
            catalog_errors.CatalogBuildError, "catalog_datasets_to_embed_limit"
        ):
            self.run_window()

        self.assert_rolled_back()
        self.assertEqual([], self.patches)
        self.assertEqual([], self.embedding_inputs)
        self.assertEqual({self.seed.index}, self.indexes.keys())

    def assert_reuse_refused(self):
        self.extent(EXTENT_A)
        with self.assertRaisesRegex(
            catalog_errors.CatalogBuildError,
            "catalog_vector_reuse_evidence_invalid",
        ):
            self.run_window()
        self.assert_rolled_back()
        self.assertEqual([], self.patches)
        self.assertEqual([], self.embedding_inputs)
        self.assertEqual({self.seed.index}, self.indexes.keys())

    def test_a_writable_index_provides_no_vectors(self):
        self.seed.definition["settings"]["index"]["blocks.write"] = "false"
        self.assert_reuse_refused()

    def test_an_index_with_other_vectors_provides_none(self):
        self.cfg["seed"]["vectors_sha256"] = "0" * 64
        self.assert_reuse_refused()


class LargeRecord(bytes):
    """A stored vector record that reports a size of 20 MiB."""

    def __len__(self):
        return 20 * 1024**2


class FieldLossTests(RefreshFixture):
    document_count = 12

    def prepare_rows(self):
        super().prepare_rows()
        for row in self.rows:
            row.update(
                start_time="2024-01-01",
                license_id="cc-by",
                license_title="CC-BY 4.0",
                tags=[{"name": "rain"}],
                organization={"title": "雨量站 Rain Lab"},
                process_step="Read twice",
            )

    def test_losses_warn_but_the_catalog_goes_live(self):
        for row in self.rows[:10]:
            row.update(
                start_time="2024/01/01",
                notes="",
                subjects=row.pop("tags"),
                organization={"title": "Rain Lab"},
                process_step="",
            )
        self.set_window()
        code, result = self.run_cli("--record-scheduled-result")
        self.assertEqual((0, "refreshed"), (code, result["status"]))
        self.assertEqual(
            result["bundle_id"], self.state()["active"]["bundle_id"]
        )
        examples = [row["id"] for row in self.rows[:3]]
        expected = {
            name: {"count": 10, "shared": 12, "examples": examples}
            for name in ("time", "notes", "tags", "process")
        }
        saved = json.loads((self.root / "last-run.json").read_bytes())
        for outcome in (result, saved, refresh_status.last_refresh()):
            self.assertEqual(expected, outcome["lost_entries"])
        self.assertEqual(result["next_step"], saved["next_step"])
        self.assertIn("10/12", saved["next_step"])
        code, preflight = self.run_cli("--preflight")
        self.assertEqual(0, code)
        self.assertEqual(expected, preflight["last_refresh"]["lost_entries"])
        self.assertEqual("ok", refresh_status.check())

    def test_ordinary_night_has_no_warning(self):
        for row in self.rows:
            row.update(title="New title", license_title="CC-BY 3.0")
        self.set_window()
        code, result = self.run_cli("--record-scheduled-result")
        self.assertEqual((0, "refreshed"), (code, result["status"]))
        self.assertNotIn("lost_entries", result)
        self.assertNotIn("next_step", result)


class VectorReuseLimitTests(RefreshFixture):
    document_count = 20

    def setUp(self):
        super().setUp()
        # Each document gets its own numbers, also whole ones. Reading them
        # back in another form would change the digest.
        for number, document in enumerate(self.seed.documents.values(), 1):
            vector = [number, 0.1 * number, -1e-7] + [0.0] * 765
            document["content_chunk_vector"] = [{"vector": vector}]
        proof = verify_projection.verify_vectors(
            self.seed, self.bundle, self.seed.index
        )
        self.cfg["seed"]["vectors_sha256"] = proof["vectors_sha256"]
        store = SimpleNamespace(
            canonical=lambda value: LargeRecord(canonical_json(value))
        )
        self.use_patch(reuse, "private_io", store)

    def vectors(self, index):
        return {
            key: json.dumps(document["content_chunk_vector"])
            for key, document in index.documents.items()
        }

    def test_a_catalog_above_256_mib_reuses_every_vector(self):
        result = self.run_window()
        self.assertEqual(
            (20, 0), (result["reused_documents"], result["over_reuse_limit"])
        )
        self.assertEqual([], self.embedding_inputs)
        active = self.state()["active"]
        index = self.indexes[refresh_preflight.catalog_index_name(active)]
        self.assertEqual(self.vectors(self.seed), self.vectors(index))

    def test_result_counts_the_datasets_above_the_limit(self):
        with patch.object(reuse, "MAX_EXPORT_BYTES", 19 * 20 * 1024**2):
            result = self.run_window()
        self.assertEqual("refreshed", result["status"])
        self.assertEqual(
            (19, 1), (result["reused_documents"], result["over_reuse_limit"])
        )
        self.assertEqual(1, len(self.embedding_inputs))


class LegacyEmbeddingRefreshTests(RefreshFixture):
    document_count = 20
    record_seed_embedding = False

    def test_unchanged_legacy_bundle_records_identity_on_first_nightly_refresh(
        self,
    ):
        self.assertIsNone(self.bundle.embedding_identity)
        self.extent(EXTENT_A)
        result = self.run_window()

        self.assertEqual("refreshed", result["status"])
        self.assertEqual(
            {"added": 0, "missing": 0, "changed": 0}, result["diff"]
        )
        self.assertEqual(self.document_count, result["reused_documents"])
        self.assertEqual([], self.embedding_inputs)
        active = self.state()["active"]
        bundle = CatalogBundle.load(
            Path(active["bundle_path"]),
            expected_manifest_sha256=active["manifest"],
        )
        self.assertEqual(
            chunks.embedding_identity(self.cfg["embedding"]),
            bundle.embedding_identity,
        )
        self.assertEqual("unchanged", self.run_window(day=16)["status"])


class EmbeddingIdentityRefreshTests(RefreshFixture):
    def assert_identity_change_recomputes_all_documents(self):
        self.extent(EXTENT_A)
        self.set_window()
        code, report = self.run_cli()
        self.assertEqual(1, code)
        self.assertEqual("paused", report["status"])
        self.assertEqual(
            "catalog_embedding_identity_changed", report["reason"]
        )
        self.assertEqual([], self.embedding_inputs)
        self.assertEqual({self.seed.index}, self.indexes.keys())

        # Bypass just the preflight. The donor still has its real identity.
        with (
            patch.dict(
                os.environ,
                {
                    embedding.API_MANIFEST: embedding.catalog_manifest(
                        self.cfg["embedding"]
                    )
                },
            ),
            patch.object(
                chunks,
                "matches_build",
                wraps=chunks.matches_build,
                side_effect=[True, DEFAULT, DEFAULT],
            ),
            patch.object(
                build_index, "_admit", return_value=self.document_count
            ),
        ):
            result = self.run_window(day=16)
        self.assertEqual("refreshed", result["status"])
        self.assertEqual(0, result["reused_documents"])
        self.assertCountEqual(
            [
                embedding.document_text(row["title"], part)
                for row in self.bundle.documents
                for part in chunks.split(row["content"])
            ],
            self.embedding_inputs,
        )

    def test_model_change_keeps_the_previous_slot(self):
        self.assertEqual("refreshed", self.run_window()["status"])
        self.extent(EXTENT_A)
        self.assertEqual("refreshed", self.run_window(day=16)["status"])
        state = self.state()
        previous = state["previous"]
        self.assertNotEqual("seed", previous["slot"])
        self.cfg["embedding"][embedding.CATALOG_MANIFEST] = (
            embedding.C1_MODEL_DIGEST
        )
        with patch.object(
            retirement, "retire", wraps=retirement.retire
        ) as retire:
            report = self.run_window(day=17)
        self.assertEqual(
            "catalog_embedding_identity_changed", report["reason"]
        )
        retire.assert_not_called()
        self.assertEqual(state, self.state())
        self.assertIn(record.name(previous["slot"]), self.standbys)
        self.assertIn(
            refresh_preflight.catalog_index_name(previous), self.indexes
        )

    def test_model_digest_change_misses_every_document(self):
        self.cfg["embedding"][embedding.CATALOG_MANIFEST] = (
            embedding.C1_MODEL_DIGEST
        )
        self.assert_identity_change_recomputes_all_documents()

    def test_model_reference_change_misses_every_document(self):
        with patch.object(embedding, "MODEL", "fixture-embedding:alternate"):
            self.assert_identity_change_recomputes_all_documents()

    def test_document_template_change_misses_every_document(self):
        with patch.object(
            embedding, "DOCUMENT_TEMPLATE", "{title}\n{content}"
        ):
            self.assert_identity_change_recomputes_all_documents()

    def test_chunk_settings_change_misses_every_document(self):
        with patch.dict(chunks.PROFILE, {"length.boundary.enabled": "false"}):
            self.assert_identity_change_recomputes_all_documents()
