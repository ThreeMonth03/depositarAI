"""Interrupt a real refresh at each operation of the offline cluster."""

import os
import shutil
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
from depositarai.operations.catalog.verify_projection import verify_vectors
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
from depositarai.operations.deployment.refresh import (
    export as refresh_export,
)
from depositarai.operations.deployment.refresh import visibility as watchdog
from depositarai.operations.deployment.release import capacity
from depositarai.operations.metadata_sync import (
    scan_pair,
    snapshot,
    visibility,
)
from depositarai.operations.shared import source_identity
from depositarai.transport.http import UrllibTransport
from tests.deployment.k3s.refresh.stand_in_site import RefreshFixture


def index_call(client: Any, method: str, path: str, *args: Any, **kw: Any):
    if path.startswith("/_plugins/"):
        return f"{method} {path.split('/')[-2]}"
    endpoint = path.split("/")[-1]
    return f"{method} {endpoint if endpoint.startswith('_') else 'index'}"


class Operations:
    """Count actual calls, including retries and cleanup after a failure."""

    def __init__(self, fail: int = 0, mode: str = "before"):
        self.fail = fail
        self.mode = mode
        self.not_found: set[int] = set()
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
            if (number == self.fail and self.mode != "lost") or (
                self.mode == "persistent" and number > self.fail
            ):
                self.failed.append(label)
                raise OSError("injected failure")
            try:
                result = original(*args, **kwargs)
            except FileNotFoundError:
                self.not_found.add(number)
                raise
            if number == self.fail:
                self.failed.append(label)
                raise OSError("lost reply")
            return result

        # Only the transport stand-in must suppress method binding.
        replacement = (
            Mock(side_effect=call) if obj is UrllibTransport else call
        )
        self.stack.enter_context(patch.object(obj, name, replacement))

    def disk(self, module: Any):
        # Keep the fixture, pytest and the rest of the process off this disk.
        disk = SimpleNamespace(**vars(os))
        self.stack.enter_context(patch.object(module, "os", disk))
        return disk

    def install(self, site: RefreshFixture):
        for module in (private_io, artifacts, snapshot):
            disk = self.disk(module)
            for name in ("mkdir", "link", "replace", "unlink", "fsync"):
                self.watch(
                    disk,
                    name,
                    lambda *a, op=name, prefix=module.__name__, **kw: (
                        f"{prefix} {op}"
                    ),
                )
        disk = self.disk(watchdog)
        self.watch(disk, "unlink", lambda *a, **kw: "remove download")
        self.watch(disk, "fsync", lambda fd: "sync download folder")
        disk = self.disk(refresh_export)
        self.watch(disk, "fsync", lambda fd: "sync archive")
        self.watch(visibility, "dataset_state")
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
    published = False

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
        self.set_window()
        self.time.time.side_effect = lambda: self.wall.timestamp()
        self.use_patch(scan_pair, "operator_time", self.time.time)
        self.use_patch(watchdog.withdrawals, "time", self.time)
        self.use_patch(
            visibility, "dataset_state", return_value=visibility.PRIVATE
        )
        self.hidden = self.rows.pop()["id"]
        self.archive = refresh_export.offered(self.root)
        self.original_download = self.archive.read_bytes()
        assert self.hidden in self.downloaded()
        assert not self.withdrawn
        self.previous = self.cfg["seed"]["manifest"]
        replace = Path.replace

        def publish(path, target):
            result = replace(path, target)
            if target == self.archive:
                self.check_download()
            return result

        self.use_patch(Path, "replace", publish)

    def withdrawal_map(self, verb, patch):
        result = super().withdrawal_map(verb, patch)
        if verb == "patch":
            assert not self.archive.exists()
            self.published = True
        if self.published:
            assert self.withdrawn[self.hidden]["evidence"] == "private"
        return result

    def patch_route(self, args):
        super().patch_route(args)
        assert self.published
        self.verify()

    def check_download(self):
        assert self.published
        assert self.archive.read_bytes() != self.original_download
        ids = self.downloaded()
        assert self.hidden not in ids
        return ids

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
        proof = verify_vectors(index, bundle, index.index)
        if active is state["active"]:
            assert active["vectors_sha256"] == proof["vectors_sha256"]
        pod = spec["template"]["spec"]
        [volume] = [v for v in pod["volumes"] if v["name"] == "eligibility"]
        data = self.kube_call("get", "configmap", volume["configMap"]["name"])
        listed = eligibility.parse(
            data["data"][eligibility.FILE_NAME].encode()
        )
        if self.published:
            assert listed.datasets[self.hidden]["evidence"] == "private"
        else:
            assert self.hidden not in listed.ids
        return "pending" in state

    def restart(self, mode):
        if self.published and self.archive.exists():
            self.check_download()
        pending = self.verify()
        self.set_window(day=16)
        code, result = self.run_cli("--record-scheduled-result")
        if pending and mode == "persistent":
            assert code == 1
            assert result["status"] == "failed"
            assert "finish-an-interrupted-refresh" in result["next_step"]
            assert self.run_cli("--rollback")[0] == 0
            assert not self.verify()
            return None
        assert code == 0, result
        assert result["status"] in {"unchanged", "refreshed"}
        return self.final_state()

    def final_state(self):
        assert not self.verify()
        assert self.routed != "seed"
        ids = self.check_download()
        state = self.state()
        assert state["previous"]["manifest"] == self.previous
        assert not state.get("previous_unserved")
        assert "retiring" not in state
        active = state["active"]
        assert set(self.indexes) == {
            self.seed.index,
            preflight.catalog_index_name(active),
        }
        assert ids == self.bundle.by_id.keys()
        return (
            active["bundle_id"],
            active["manifest"],
            active["vectors_sha256"],
            self.withdrawal_version,
            self.withdrawn[self.hidden]["evidence"],
            ids,
        )


@pytest.fixture(scope="module", autouse=True)
def seed(tmp_path_factory):
    # This site gets a download too, so no other test may copy it.
    template = Night.starting_site(tmp_path_factory.mktemp("seed"))
    Night.seed_template = template
    site = Night()
    try:
        site.setUp()
        site.set_window()
        with private_io.locked_directory(site.root) as fd:
            refresh_export._write(site.cfg, fd, keep_current=False)
        shutil.copytree(
            refresh_export.offered(site.root).parent,
            refresh_export.offered(template.root).parent,
        )
    finally:
        site.doCleanups()
    baseline = Operations()
    return baseline, exercise(baseline)


def exercise(operations: Operations):
    site = Night()
    try:
        site.prepare_site()
        if operations.fail:
            # The clean run checks the saved reader in two subprocesses.
            # The injected runs still build and read the SQLite file.
            site.use_patch(refresh_export, "_check_reader")
        with operations.stack:
            operations.install(site)
            code, result = site.run_cli("--record-scheduled-result")
        if not operations.fail:
            assert (code, result["status"]) == (0, "refreshed")
            return site.final_state()
        assert operations.failed
        if result.get("stage") == "commit":
            assert site.routed != "seed"
            assert "finish-an-interrupted-refresh" in result["next_step"]
        return site.restart(operations.mode)
    finally:
        site.doCleanups()


@pytest.mark.parametrize("mode", ["before", "persistent", "lost"])
@pytest.mark.parametrize("shard", range(4))
def test_each_refresh_operation(seed, mode: str, shard: int):
    baseline, expected = seed
    errors = []
    for number, label in enumerate(baseline.calls, 1):
        if number % 4 != shard:
            continue
        # A missing journal or an already removed temporary file raised
        # before it could return a successful reply.
        if mode == "lost" and number in baseline.not_found:
            continue
        operations = Operations(number, mode)
        try:
            actual = exercise(operations)
            assert operations.calls[:number] == baseline.calls[:number]
            assert operations.failed[:1] == [label]
            if mode == "persistent":
                assert operations.failed == operations.calls[number - 1 :]
            else:
                assert operations.failed == [label]
            if actual is not None:
                assert actual == expected
        except (AssertionError, KeyError, ValueError, OSError) as error:
            errors.append((number, label, type(error).__name__, str(error)))
    assert not errors, "\n".join(str(e) for e in errors)
