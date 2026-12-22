"""Run the staging CLI on the private-website catalog at the HTTP boundary."""

import hashlib
import io
import json
import os
import socket
import sys
import tarfile
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from search.catalog import embedding
from search.catalog.index_name import catalog_index
from search.operations import cli
from search.operations.catalog import (
    chunks,
    execution,
    projection,
    reuse,
    transport,
    writer,
)
from search.operations.deployment import k3s_refresh as refresh
from search.transport.http import HTTPResponse, UrllibTransport
from tests.catalog.fixtures import host_context
from tests.catalog.test_direct_writer import SHARDS, VECTOR, Index
from tests.catalog.test_transport import Response
from tests.support.language_fixture import language_bundle
from tests.support.sealed_catalog_fixture import SealedCatalogFixture, _record

# This module also runs under unittest in an environment without pytest.
if "pytest" in sys.modules:
    import pytest

    pytestmark = [pytest.mark.image, pytest.mark.dedicated]


def write_record(root, name, value):
    execution.write_record(root, name, value, replace=True)


class ShadowIndex(Index):
    def __init__(self, bundle):
        super().__init__(bundle)
        self.calls = []
        self.persist_block = True

    def request(self, method, path, payload, **options):
        self.calls.append((method, path))
        if path.endswith("/_block/write"):
            if self.persist_block:
                self.definition["settings"]["index"]["blocks.write"] = "true"
            return 200, {"acknowledged": True, "shards_acknowledged": True}
        if path.endswith("/_search") and "ids" in payload["query"]:
            identifiers = payload["query"]["ids"]["values"]
            hits = [
                self.row(key) for key in identifiers if key in self.documents
            ]
            return 200, {
                "_shards": SHARDS,
                "timed_out": False,
                "hits": {
                    "total": {"relation": "eq", "value": len(hits)},
                    "hits": hits,
                },
            }
        return super().request(method, path, payload, **options)


class Wire:
    def __init__(self, index):
        self.index = index
        self.sock = self

    def request(self, method, path, *, body, headers):
        ndjson = headers["Content-Type"] == "application/x-ndjson"
        payload = (
            (body.decode() if ndjson else json.loads(body)) if body else None
        )
        status, result = self.index.request(
            method, path, payload, ndjson=ndjson
        )
        self.response = Response(json.dumps(result).encode(), status=status)

    def getresponse(self):
        return self.response

    def settimeout(self, timeout):
        assert timeout > 0

    def abort(self):
        raise AssertionError("unexpected HTTP timeout")

    def finish(self):
        pass


class StagingTests(unittest.TestCase):
    def prepare(self, fixture, *, omit_first=False, bootstrap=False):
        self.addCleanup(fixture.close)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        bundle = fixture.bundle
        self.source = cli.ROOT
        revision = os.environ.get("CI_CATALOG_STAGING_REVISION", "a" * 40)
        archive = self.source / ".source.tar"
        if not archive.exists():
            self.source = root / "source"
            self.source.mkdir()
            archive = self.source / archive.name
            (self.source / "source.txt").write_bytes(b"source fixture\n")
            with tarfile.open(
                archive, "w", pax_headers={"comment": revision}
            ) as stream:
                stream.add(self.source / "source.txt", arcname="source.txt")
        slot = root / f"{bundle.bundle_id[:12]}-{revision[:12]}"
        cache = root / "vector-cache"
        state = root / "work"
        state.mkdir(mode=0o700)
        inputs = {
            "revision": revision,
            "source_archive_sha256": hashlib.sha256(
                archive.read_bytes()
            ).hexdigest(),
            "project": "opensearch-search",
            "manifest_sha256": fixture.manifest_sha256,
            "bundle_id": bundle.bundle_id,
            "bundle": str(fixture.path),
            "state": str(state),
            "known_id": bundle.documents[0]["dataset_id"],
            "document_count": len(bundle.documents),
            "vector_chunk_count": sum(
                len(chunks.split(row["content"])) for row in bundle.documents
            ),
            "embedding": {
                embedding.CATALOG_MANIFEST: embedding.MODEL_DIGEST,
                "services": {
                    "ollama-embedding": {
                        "image": embedding.IMAGE,
                        "environment": {
                            "CUDA_VISIBLE_DEVICES": "-1",
                            "NVIDIA_VISIBLE_DEVICES": "void",
                            "DEPOSITAR_EMBEDDING_MODEL": embedding.MODEL,
                        },
                    }
                },
            },
            "ca": str(root / "ca"),
            "password": str(root / "password"),
        }
        Path(inputs["ca"]).write_text("fixture CA")
        Path(inputs["password"]).write_text("a" * 64 + "\n")
        self.input_path = root / "inputs.json"
        self.responses = []
        self.index = ShadowIndex(bundle)
        if bootstrap:
            inputs.update(bootstrap=True, embedding_cpu=2)
        else:
            slot.mkdir(mode=0o700)
            inputs.update(donor_root=str(slot), donor_cache=str(cache))
            self.export_donor(bundle, slot, cache, inputs, omit_first)
        self.input_path.write_text(json.dumps(inputs))

    def export_donor(self, bundle, slot, cache, inputs, omit_first):
        index = Index(bundle)
        recipe = "f" * 64
        scan = writer.write_documents(
            lambda: index,
            bundle,
            recipe=recipe,
            intent_root=slot / "intents",
            donor=lambda *_args: None,
            embed=lambda texts: [VECTOR for _ in texts],
            limit=len(bundle.documents),
            deadline=time.monotonic() + 600,
        )
        context = host_context(
            slot, bundle, bundle.manifest_sha256, len(bundle.documents)
        )
        compose = inputs["embedding"]
        context["compose"] = compose
        context["plan"].update(
            revision=inputs["revision"],
            bundle_path=inputs["bundle"],
            compose_sha256=execution.digest_record(compose),
        )
        write_record(slot, "plan.json", context["plan"])
        write_record(slot, "compose.json", compose)
        write_record(
            slot,
            "catalog-build.json",
            {
                "profile": reuse._direct_profile(compose),
                "recipe_sha256": recipe,
                "vectors_sha256": scan["vectors_sha256"],
            },
        )
        ready = self.query_evidence(context, scan, recipe)
        reuse.export(
            context,
            index,
            projection.verify_vectors(index, bundle, scan["index"]),
            ready,
        )
        (slot / "vector-cache").rename(cache)
        if omit_first:
            self.omit_record(cache)
        inputs["donor_manifest_sha256"] = hashlib.sha256(
            (cache / "manifest.json").read_bytes()
        ).hexdigest()

    def query_evidence(self, context, scan, recipe):
        root = context["root"] / "query-operations"
        run_id = "1" * 32
        (root / run_id).mkdir(mode=0o700, parents=True)
        root.chmod(0o700)
        identity = {
            **execution.catalog_identity(context),
            "vectors_sha256": scan["vectors_sha256"],
            "recipe_sha256": recipe,
        }
        started = {"identity": identity, "run_id": run_id}
        complete = {
            "started_sha256": execution.digest_record(started),
            "reports": {
                "projection": {"vectors_sha256": scan["vectors_sha256"]}
            },
        }
        write_record(root, "identity.json", identity)
        write_record(root / run_id, "started.json", started)
        write_record(root / run_id, "complete.json", complete)
        return {
            **started,
            "complete_sha256": execution.digest_record(complete),
        }

    def omit_record(self, cache):
        manifest, _ = reuse._read(cache / "manifest.json", mode=0o400)
        record = cache / (manifest["entries"][0]["record_sha256"] + ".json")
        manifest["record_bytes"] -= record.stat().st_size
        manifest["entries"][0]["record_sha256"] = None
        manifest["cached_count"] -= 1
        manifest["skipped_size_limit_count"] += 1
        record.unlink()
        (cache / "manifest.json").unlink()
        reuse._write(cache / "manifest.json", manifest, immutable=True)

    def embedding(self, request, **_options):
        self.responses.append(request)
        if request.url.endswith("/api/tags"):
            value = {
                "models": [
                    {"name": embedding.MODEL, "digest": embedding.MODEL_DIGEST}
                ]
            }
        else:
            body = json.loads(request.body)
            self.assertEqual(0, body["options"]["num_gpu"])
            self.assertTrue(body["input"][0].startswith("title: "))
            value = {
                "model": embedding.MODEL,
                "embeddings": [VECTOR] * len(body["input"]),
            }
        return HTTPResponse(200, (), json.dumps(value).encode(), request.url)

    def invoke(self):
        def connection(peer, *, context, timeout):
            self.assertEqual(transport.HOST, peer)
            self.assertTrue(context.check_hostname)
            self.assertGreater(timeout, 0)
            return Wire(self.index)

        out, err = io.StringIO(), io.StringIO()
        with (
            patch.object(cli, "ROOT", self.source),
            patch.object(transport.ssl, "SSLContext"),
            patch.object(
                transport, "_PinnedHTTPSConnection", side_effect=connection
            ),
            patch.object(UrllibTransport, "send", side_effect=self.embedding),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            result = cli.main(
                [
                    "stage-catalog",
                    "--existing-service",
                    str(self.input_path),
                    "--wall-seconds",
                    "2400",
                ]
            )
        return result, json.loads(out.getvalue() or err.getvalue())

    def test_private_website_bundle_uses_the_writer_and_blocks_writes(self):
        self.prepare(language_bundle())
        result, report = self.invoke()
        self.assertEqual(0, result, report)
        self.assertEqual(
            (8, 8, 8, 0),
            tuple(
                report[key]
                for key in (
                    "document_count",
                    "vector_chunk_count",
                    "reused_documents",
                    "cache_misses",
                )
            ),
        )
        self.assertTrue(report["known_id_hit"])
        self.assertTrue(report["write_block"])
        self.assertEqual(
            ["/api/tags"],
            [
                request.url.removeprefix("http://127.0.0.1:11434")
                for request in self.responses
            ],
        )
        self.index.calls.clear()
        result, report = self.invoke()
        self.assertEqual(0, result, report)
        self.assertEqual(0, report["written_this_invocation"])
        self.assertTrue(
            all(
                not path.endswith(("/_block/write", "/_bulk", "/_refresh"))
                for _method, path in self.index.calls
            )
        )

    def test_one_miss_in_website_fixture_refuses_before_contacting_services(
        self,
    ):
        self.prepare(language_bundle(), omit_first=True)
        result, report = self.invoke()
        self.assertEqual(1, result, report)
        self.assertEqual(
            "catalog_shadow_cache_miss_limit", report["error_code"]
        )
        self.assertEqual([], self.index.calls + self.responses)

    def test_missing_donor_is_refused_before_contacting_services(self):
        self.prepare(language_bundle())
        inputs = json.loads(self.input_path.read_bytes())
        (Path(inputs["donor_cache"]) / "manifest.json").unlink()
        result, report = self.invoke()
        self.assertEqual(1, result, report)
        self.assertEqual(
            "catalog_vector_reuse_evidence_invalid", report["error_code"]
        )
        self.assertEqual([], self.index.calls + self.responses)

    def test_bootstrap_routed_refusal_and_separate_override(self):
        self.prepare(language_bundle(), bootstrap=True)
        with patch.object(socket, "getaddrinfo", return_value=[object()]):
            result, report = self.invoke()
        self.assertEqual(1, result, report)
        self.assertEqual(
            "catalog_shadow_routed_catalog_exists", report["error_code"]
        )
        self.assertEqual([], self.index.calls + self.responses)
        inputs = json.loads(self.input_path.read_bytes())
        inputs["allow_routed_bootstrap"] = True
        self.input_path.write_text(json.dumps(inputs))
        with patch.object(socket, "getaddrinfo", return_value=[object()]):
            result, report = self.invoke()
        self.assertEqual(0, result, report)
        self.assertEqual(8, report["computed_documents"])

    def test_bootstrap_refuses_when_route_dns_is_unavailable(self):
        self.prepare(language_bundle(), bootstrap=True)
        dns = [[object()], socket.gaierror(socket.EAI_AGAIN, "unavailable")]
        with patch.object(socket, "getaddrinfo", side_effect=dns):
            result, report = self.invoke()
        self.assertEqual(1, result, report)
        self.assertEqual(
            "catalog_shadow_routing_unverified", report["error_code"]
        )
        self.assertEqual([], self.index.calls + self.responses)

    def test_empty_bootstrap_produces_a_seed_accepted_by_refresh(self):
        fixture = language_bundle()
        self.prepare(fixture, bootstrap=True)
        dns = [[object()], socket.gaierror(socket.EAI_NONAME, "absent")]
        with patch.object(socket, "getaddrinfo", side_effect=dns):
            result, stage = self.invoke()
        self.assertEqual(0, result, stage)
        self.assertEqual("vectors-complete", stage["status"])
        self.assertEqual(8, stage["computed_documents"])
        self.assertEqual(0, stage["reused_documents"])
        self.assertTrue(stage["write_block"])
        self.assertTrue(stage["known_id_hit"])
        (request,) = [
            r for r in self.responses if r.url.endswith("/api/embed")
        ]
        payload = json.loads(request.body)
        self.assertEqual(stage["vector_chunk_count"], len(payload["input"]))
        self.assertEqual(2, payload["options"]["num_thread"])
        self.assert_refresh_accepts(stage, fixture.bundle)

    def assert_refresh_accepts(self, stage, bundle):
        inputs = json.loads(self.input_path.read_bytes())
        root = self.input_path.parent / "refresh"
        root.mkdir(mode=0o700)
        key = root / "key"
        key.write_text("a" * 64)
        key.chmod(0o600)
        seed = {
            "bundle_id": stage["bundle_id"],
            "bundle_path": inputs["bundle"],
            "manifest": stage["manifest_sha256"],
            "documents": stage["document_count"],
            "revision": stage["revision"],
            "vectors_sha256": stage["vectors_sha256"],
        }
        cfg = {
            "root": str(root),
            "kubeconfig": "fixture",
            "api_key": str(key),
            "embedding": inputs["embedding"],
            "seed": seed,
        }
        deployment_name = refresh.name("seed")
        deployment = {
            "metadata": {"name": deployment_name},
            "spec": {"template": {"spec": {"containers": [{"name": "api"}]}}},
        }
        resources = {
            ("service", refresh.API): {
                "metadata": {"uid": "api-service"},
                "spec": {
                    "selector": {refresh.SLOT: "seed"},
                    "clusterIP": "192.0.2.2",
                },
            },
            ("deployment", deployment_name): deployment,
            ("deployments",): {"items": [deployment]},
            ("nodes",): {
                "items": [
                    {
                        "metadata": {"name": "fixture-node"},
                        "status": {
                            "allocatable": {"cpu": "2", "memory": "2Gi"}
                        },
                    }
                ],
            },
            ("pods", "--all-namespaces"): {"items": []},
        }
        target = ("fixture-api", "192.0.2.3")

        def routed_version(peer, api_key, _timeout):
            self.assertEqual("192.0.2.2", peer)
            self.assertEqual(key.read_text(), api_key)
            return {
                "revision": seed["revision"],
                "catalog_manifest_sha256": seed["manifest"],
            }

        def respond(request, **_):
            self.assertEqual(
                "Bearer " + key.read_text(),
                dict(request.headers)["Authorization"],
            )
            url = urlsplit(request.url)
            self.assertEqual(
                ("http", "192.0.2.2", 8000, "/readyz"),
                (url.scheme, url.hostname, url.port, url.path),
            )
            ready = {
                "ready": True,
                "reranker_ready": True,
                "documents": seed["documents"],
            }
            return HTTPResponse(
                200, (), json.dumps(ready).encode(), request.url
            )

        diff = {
            "status": "no_search_change",
            "added": [],
            "missing": [],
            "changed": [],
        }
        with (
            patch.object(refresh, "datetime") as clock,
            patch.object(
                refresh.Cluster,
                "get",
                side_effect=lambda *args, **_: resources[args],
            ),
            patch.object(
                refresh,
                "check_refresh_tls",
                return_value=(
                    None,
                    {"status": "ready", "code": "ok", "findings": []},
                ),
            ),
            patch.object(refresh.Cluster, "target", return_value=target),
            patch.object(refresh.Cluster, "endpoints", return_value=[target]),
            patch.object(UrllibTransport, "send", side_effect=respond),
            patch.object(refresh, "read_routed_version", routed_version),
            patch.object(
                refresh.source_identity,
                "require_clean_revision",
                return_value=seed["revision"],
            ),
            patch.object(
                refresh.sync, "sync", return_value={"diff": diff}
            ) as sync,
        ):
            clock.now.return_value = datetime(
                2026, 12, 17, 19, 30, tzinfo=timezone.utc
            )
            self.assertEqual("unchanged", refresh.run(cfg)["status"])
        self.assertEqual(
            (inputs["bundle"], stage["manifest_sha256"]),
            sync.call_args.kwargs["baseline"],
        )
        donor = reuse.routed_lookup(
            self.index,
            bundle,
            dict(seed, slot="seed"),
            chunks.embedding_identity(cfg["embedding"]),
        )
        for row in bundle.documents:
            self.assertIsNotNone(
                donor(row["dataset_id"], chunks.split(row["content"]))
            )

    def test_exactly_five_percent_uses_the_cpu_embedding_path(self):
        rows = [_record(i, f"staging-{i}") for i in range(20)]
        rows[0]["notes"] = "雨" * 8000
        self.prepare(SealedCatalogFixture(rows), omit_first=True)
        # Tune the writer after pinning the donor built with the same profile.
        inputs = json.loads(self.input_path.read_bytes())
        inputs["embedding_cpu"] = 2
        self.input_path.write_text(json.dumps(inputs))
        result, report = self.invoke()
        self.assertEqual(0, result, report)
        self.assertEqual(19, report["reused_documents"])
        self.assertEqual(1, report["computed_documents"])
        payloads = [
            json.loads(request.body)
            for request in self.responses
            if request.url.endswith("/api/embed")
        ]
        self.assertEqual([8, 3], [len(body["input"]) for body in payloads])
        self.assertEqual(
            [2, 2], [body["options"]["num_thread"] for body in payloads]
        )

    def test_routed_writer_keeps_default_embedding_request(self):
        self.responses = []
        context = {"service": {"active": True}, "compose": {}}
        texts = ["title: example | text: chunk"] * 9
        with patch.object(UrllibTransport, "send", side_effect=self.embedding):
            embed = writer.slot_embedding(context, time.monotonic() + 200)
            self.assertEqual(9, len(list(embed(texts))))
        _, request = self.responses
        self.assertEqual(
            embedding.request_payload(texts, truncate=True),
            json.loads(request.body),
        )

    def test_same_work_volume_excludes_a_second_writer(self):
        self.prepare(language_bundle())
        state = Path(json.loads(self.input_path.read_bytes())["state"])
        with execution.operation_lock({"service": True, "root": state}):
            result, report = self.invoke()
        self.assertEqual(1, result, report)
        self.assertEqual("BlockingIOError", report["error_type"])
        self.assertEqual([], self.index.calls + self.responses)

    def test_requested_revision_must_match_source_before_writer_entry(self):
        self.prepare(language_bundle())
        inputs = json.loads(self.input_path.read_bytes())
        inputs["revision"] = "f" * 40
        self.input_path.write_text(json.dumps(inputs))
        result, report = self.invoke()
        self.assertEqual(1, result, report)
        self.assertEqual(
            "catalog_shadow_source_mismatch", report["error_code"]
        )
        self.assertEqual([], self.index.calls + self.responses)

    def test_same_commit_with_extra_source_is_refused(self):
        self.prepare(language_bundle())
        inputs = json.loads(self.input_path.read_bytes())
        with tempfile.TemporaryDirectory() as path:
            self.source = Path(path)
            with tarfile.open(
                self.source / ".source.tar",
                "w",
                pax_headers={"comment": inputs["revision"]},
            ) as stream:
                member = self.source / "source.txt"
                member.touch()
                stream.add(member, arcname=member.name)
            archive = self.source / ".source.tar"
            inputs["source_archive_sha256"] = hashlib.sha256(
                archive.read_bytes()
            ).hexdigest()
            self.input_path.write_text(json.dumps(inputs))
            (self.source / "extra.py").touch()
            result, report = self.invoke()
        self.assertEqual(1, result, report)
        self.assertEqual(
            "catalog_shadow_source_mismatch", report["error_code"]
        )
        self.assertEqual([], self.index.calls + self.responses)

    def test_archive_requires_regular_file_data(self):
        self.prepare(language_bundle())
        inputs = json.loads(self.input_path.read_bytes())
        with tempfile.TemporaryDirectory() as path:
            self.source = Path(path)
            (self.source / "source.txt").touch()
            archive = self.source / ".source.tar"
            member = tarfile.TarInfo("source.txt")
            member.type = tarfile.FIFOTYPE
            with tarfile.open(
                archive, "w", pax_headers={"comment": inputs["revision"]}
            ) as stream:
                stream.addfile(member)
            inputs["source_archive_sha256"] = hashlib.sha256(
                archive.read_bytes()
            ).hexdigest()
            self.input_path.write_text(json.dumps(inputs))
            result, report = self.invoke()
        self.assertEqual(1, result, report)
        self.assertEqual(
            "catalog_shadow_source_mismatch", report["error_code"]
        )
        self.assertEqual([], self.index.calls + self.responses)

    def test_completion_requires_matching_counts_hit_and_read_back_block(self):
        for issue, error in (
            ("chunks", "catalog_shadow_baseline_mismatch"),
            ("known_id", "catalog_projection_inventory_incomplete"),
            ("block", "catalog_shadow_write_block_unverified"),
        ):
            with self.subTest(issue=issue):
                self.prepare(language_bundle())
                inputs = json.loads(self.input_path.read_bytes())
                if issue == "chunks":
                    inputs["vector_chunk_count"] += 1
                elif issue == "known_id":
                    inputs["known_id"] = "missing-fixture-id"
                else:
                    self.index.persist_block = False
                self.input_path.write_text(json.dumps(inputs))
                result, report = self.invoke()
                self.assertEqual(1, result, report)
                self.assertEqual(error, report["error_code"])
                self.assertFalse(
                    (Path(inputs["state"]) / "catalog-build.json").exists()
                )

    def test_only_shadow_service_and_exact_index_can_write_block(self):
        path = "/" + catalog_index("b" * 64) + "/_block/write"
        index = path.split("/")[1]
        with patch.object(transport.ssl, "SSLContext"):
            with self.assertRaisesRegex(ValueError, "peer_invalid"):
                transport.OpenSearchClient(
                    "external.test", b"CA", "a" * 64, shadow_index=index
                )
            client = transport.OpenSearchClient(
                transport.HOST, b"CA", "a" * 64, shadow_index=index
            )
            for wrong in (
                "/_bulk",
                "/fess.search/_mapping",
                "/" + catalog_index("c" * 64),
            ):
                with self.assertRaisesRegex(ValueError, "operation_invalid"):
                    client.request("GET", wrong)
            compose = transport.OpenSearchClient("172.30.0.2", b"CA", "a" * 64)
            with self.assertRaisesRegex(ValueError, "operation_invalid"):
                compose.request("PUT", path)
