"""Interrupt a real refresh at each operation of the offline cluster."""

import os
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

import pytest

from depositarai import eligibility, private_io
from depositarai.catalog.build import storage as artifacts
from depositarai.catalog.bundle import CatalogBundle
from depositarai.operations.catalog import (
    access,
    transport,
    verify_projection,
    writer,
)
from depositarai.operations.deployment.refresh import (
    candidate,
    cluster,
    difference,
    preflight,
    prepare,
    reader,
    record,
    recovery,
    retirement,
    run,
    timing,
)
from depositarai.operations.deployment.refresh import export as refresh_export
from depositarai.operations.deployment.release import capacity
from depositarai.operations.metadata_sync import snapshot
from depositarai.operations.shared import source_identity
from depositarai.transport.http import UrllibTransport
from tests.deployment.k3s.test_refresh import RefreshFixture


def index_call(client: Any, method: str, path: str, *args: Any, **kw: Any):
    if path.startswith("/_plugins/"):
        return f"{method} {path.split('/')[-2]}"
    endpoint = path.split("/")[-1]
    return f"{method} {endpoint if endpoint.startswith('_') else 'index'}"


class Operations:
    """Count actual calls, including retries and cleanup after a failure."""

    def __init__(self, fail: int = 0, persistent: bool = False):
        self.fail = fail
        self.persistent = persistent
        self.calls: list[str] = []
        self.failed: list[str] = []
        self.stack = ExitStack()

    def watch(
        self,
        obj: Any,
        name: str,
        describe: Callable[..., str] | None = None,
    ):
        original = getattr(obj, name)

        def call(*args: Any, **kwargs: Any):
            label = describe(*args, **kwargs) if describe else name
            self.calls.append(label)
            number = len(self.calls)
            if number == self.fail or (self.persistent and number > self.fail):
                self.failed.append(label)
                raise OSError("injected failure")
            return original(*args, **kwargs)

        replacement = call if obj is Path else Mock(side_effect=call)
        self.stack.enter_context(patch.object(obj, name, replacement))

    def disk(self, module: Any):
        # Keep the fixture, pytest and the rest of the process off this disk.
        disk = SimpleNamespace(**vars(os))
        self.stack.enter_context(patch.object(module, "os", disk))
        for name in ("mkdir", "link", "replace", "unlink", "fsync"):
            self.watch(
                disk, name, lambda *a, op=name, **kw: f"{module.__name__} {op}"
            )

    def install(self, site: RefreshFixture):
        for module in (private_io, artifacts, snapshot):
            self.disk(module)
        self.watch(artifacts, "rename_noreplace")
        self.watch(artifacts, "write_gzip_jsonl")
        self.watch(artifacts, "_write_plain")
        self.watch(
            private_io,
            "write_file",
            lambda fd, name, *a, **kw: (
                "write " + (name if name == record.STATE else "record")
            ),
        )
        self.watch(Path, "mkdir", lambda path, *a, **kw: "mkdir")
        self.watch(
            Path, "replace", lambda path, target: "replace " + target.name
        )
        self.watch(Path, "unlink", lambda path, **kw: "unlink " + path.name)
        self.watch(
            Path,
            "write_bytes",
            lambda path, data: "write " + (path.suffix or path.name),
        )
        self.watch(Path, "chmod", lambda path, mode: "chmod " + path.suffix)

        self.watch(
            site.cluster,
            "call",
            lambda verb, kind, *a, **kw: (
                f"{verb} {kw['body']['kind'] if verb == 'create' else kind}"
            ),
        )
        self.watch(site.cluster, "target")
        self.watch(site.cluster, "endpoints")
        self.watch(cluster, "read_routed_version")
        self.watch(
            UrllibTransport,
            "send",
            lambda request, **kw: request.url.rsplit("/", 1)[-1],
        )
        self.watch(
            transport.OpenSearchClient.request, "side_effect", index_call
        )
        self.watch(preflight, "check_refresh_tls")
        self.watch(run, "require_clear_journal")
        self.watch(candidate, "candidate_spec")
        self.watch(candidate, "read_secret")
        self.watch(preflight, "read_secret")
        self.watch(preflight, "read_record")
        self.watch(reader, "limits")
        self.watch(capacity, "refresh_capacity")
        self.watch(difference, "review")
        self.watch(access, "_verify")
        self.watch(verify_projection, "verify_vectors")
        self.watch(candidate, "remaining")
        self.watch(prepare, "remaining")
        self.watch(recovery, "remaining")
        self.watch(cluster, "remaining")
        self.watch(prepare, "candidate_release")
        self.watch(timing, "wait_for_promotion")
        self.watch(timing, "promotion_deadline")
        for module in (prepare, candidate, recovery, retirement, preflight):
            self.watch(module, "check", lambda _: "verify")
        self.watch(site.cluster, "verify_ready")

        self.watch(source_identity, "require_clean_revision")
        self.watch(private_io, "verify_directory")
        self.watch(writer, "_require", lambda _, code: code)
        self.watch(cluster, "check", lambda _: "verify")


class Night(RefreshFixture):
    def prepare_site(self):
        self.setUp()
        self.use_candidate_rollout(ready_after=0)
        deployment = self.standbys[record.API]["spec"]
        container = deployment["template"]["spec"]["containers"][0]
        container["env"] = [
            {"name": "SEARCH_API_BUNDLE_PATH"},
            {"name": "SEARCH_API_MANIFEST_SHA256"},
        ]
        container["volumeMounts"].append({"name": "catalog-bundle"})
        record.candidate_spec(
            deployment,
            self.cfg["cache_claim"],
            {**self.cfg["seed"], "slot": "seed"},
        )
        self.hidden = self.rows[0]["id"]
        self.withdrawn[self.hidden] = {
            "evidence": "manual",
            "observed_at": "2026-07-01T00:00:00Z",
        }
        self.set_window()
        self.previous = self.cfg["seed"]["manifest"]

    def verify(self):
        state = (
            self.state()
            if (self.root / record.STATE).exists()
            else {"active": {**self.cfg["seed"], "slot": "seed"}}
        )
        active = state["active"]
        if "pending" in state and self.routed == state["pending"]["slot"]:
            active = state["pending"]
        assert self.routed == active["slot"]
        assert self.replicas[self.routed] == 1
        assert self.manifests[self.routed] == active["manifest"]
        assert active["manifest"] in {
            self.previous,
            self.bundle.manifest_sha256,
        }
        bundle = CatalogBundle.load(
            Path(active["bundle_path"]),
            expected_manifest_sha256=active["manifest"],
        )
        assert bundle.bundle_id == active["bundle_id"]
        index = self.indexes[preflight.catalog_index_name(active)]
        assert index.index == preflight.catalog_index_name(active)
        assert index.documents.keys() == bundle.by_id.keys()
        assert index.definition["settings"]["index"]["blocks.write"] == "true"
        spec = self.standbys[record.name(self.routed)]["spec"]
        claim, actual = record.served_catalog(spec)
        assert claim == self.cfg["cache_claim"]
        assert actual == {key: active[key] for key in actual}
        # A pending record was written before the index was built. Read
        # back the actual projection even when it has no vector digest yet.
        proof = verify_projection.verify_vectors(index, bundle, index.index)
        if active is state["active"]:
            assert active["vectors_sha256"] == proof["vectors_sha256"]
        pod = spec["template"]["spec"]
        [volume] = [v for v in pod["volumes"] if v["name"] == "eligibility"]
        data = self.kube_call("get", "configmap", volume["configMap"]["name"])
        listed = eligibility.parse(
            data["data"][eligibility.FILE_NAME].encode()
        )
        assert listed.datasets[self.hidden]["evidence"] == "manual"
        return "pending" in state

    def restart(self):
        path = refresh_export.offered(self.root)
        if path.exists():
            assert self.hidden not in self.downloaded()
        pending = self.verify()
        self.set_window(day=16)
        code, result = self.run_cli()
        if pending:
            assert code == 1
            assert result["status"] == "failed"
            assert "finish-an-interrupted-refresh" in result["next_step"]
            assert self.run_cli("--rollback")[0] == 0
            assert not self.verify()
        else:
            assert code == 0, result
            assert result["status"] in {"unchanged", "refreshed"}
            assert not self.verify()
            assert self.routed != "seed"
            path = refresh_export.offered(self.root)
            assert path.exists()
            assert self.hidden not in self.downloaded()


@pytest.fixture(scope="module", autouse=True)
def seed():
    with Night.shared_seed():
        yield


def exercise(operations: Operations):
    site = Night()
    try:
        site.prepare_site()
        with operations.stack:
            operations.install(site)
            code, result = site.run_cli("--record-scheduled-result")
        if not operations.fail:
            assert (code, result["status"]) == (0, "refreshed")
            assert not site.verify()
        else:
            assert operations.failed
            if result.get("stage") == "commit":
                assert site.routed != "seed"
                assert "finish-an-interrupted-refresh" in result["next_step"]
            site.restart()
    finally:
        site.doCleanups()


@pytest.mark.parametrize("persistent", [False, True])
@pytest.mark.parametrize("shard", range(4))
def test_each_refresh_operation(persistent: bool, shard: int):
    baseline = Operations()
    exercise(baseline)
    errors = []
    for number, label in enumerate(baseline.calls, 1):
        if number % 4 != shard:
            continue
        operations = Operations(number, persistent)
        try:
            exercise(operations)
            assert operations.calls[:number] == baseline.calls[:number]
            assert operations.failed[:1] == [label]
            if persistent:
                assert operations.failed == operations.calls[number - 1 :]
            else:
                assert operations.failed == [label]
        except (AssertionError, KeyError, ValueError, OSError) as error:
            errors.append((number, label, type(error).__name__, str(error)))
    assert not errors, "\n".join(str(e) for e in errors)
