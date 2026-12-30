"""Build the first catalog with an index and a model at the HTTP boundary."""

import copy
import json
import os
import ssl
import subprocess
from base64 import b64decode
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import DEFAULT, patch
from urllib.parse import urlsplit

import pytest

from depositarai.catalog import embedding, policy
from depositarai.catalog.embedding import CATALOG_MANIFEST, MODEL_DIGEST
from depositarai.operations.catalog import (
    access,
    build_index,
    chunks,
    reuse,
    transport,
    writer,
)
from depositarai.operations.deployment.install import (
    catalog,
    inputs,
    nightly,
    run,
)
from depositarai.operations.deployment.refresh import (
    cluster,
    preflight,
    prepare,
)
from depositarai.operations.deployment.refresh import record as journal
from depositarai.operations.deployment.refresh import run as refresh
from depositarai.operations.metadata_sync import (
    ckan,
    scan_pair,
    storage,
    sync,
    visibility,
)
from depositarai.operations.metadata_sync.errors import MetadataSourceError
from depositarai.operations.shared import source_identity
from depositarai.operations.shared.digests import canonical_json_sha256
from depositarai.site import SITE
from depositarai.transport.http import HTTPResponse, UrllibTransport
from tests.catalog.test_access import AccessClient
from tests.catalog.test_direct_writer import VECTOR, RecordingIndex
from tests.catalog.test_transport import Response
from tests.metadata_sync.fixtures import dataset, keyset_page
from tests.support.sealed_catalog_fixture import _record

PEERS = ("172.30.0.2", "172.30.0.4")
REVISION = "a" * 40


def images(letter):
    """Describe the program that computes the vectors in the cluster."""
    model = {
        "image": "ollama/ollama@sha256:" + letter * 64,
        "environment": {"DEPOSITAR_EMBEDDING_MODEL": embedding.MODEL},
    }
    services = {"ollama-embedding": model}
    return {CATALOG_MANIFEST: MODEL_DIGEST, "services": services}


IMAGES, OTHER_IMAGES = images("a"), images("b")


class Users(AccessClient):
    """Let the read-only user search the documents of the index."""

    def query_user_response(self, method, path, credentials):
        status, body = super().query_user_response(method, path, credentials)
        if status == 200:
            body["hits"]["total"]["value"] = self.count
        return status, body


class Server:
    """Play OpenSearch and the program that computes the vectors."""

    def __init__(self, bundle):
        self.index = RecordingIndex(bundle)
        self.users = Users(len(bundle.documents), index=self.index.index)
        self.deleted = 0
        self.inputs = []

    def send(self, request, **_options):
        assert request.url.startswith(f"http://{PEERS[1]}:11434/api/")
        if request.url.endswith("/api/tags"):
            tag = {"name": embedding.MODEL, "digest": MODEL_DIGEST}
            value = {"models": [tag]}
        else:
            body = json.loads(request.body)
            self.inputs.append(body)
            vectors_ = [VECTOR] * len(body["input"])
            value = {"model": embedding.MODEL, "embeddings": vectors_}
        return HTTPResponse(200, (), json.dumps(value).encode(), request.url)

    def connect(self, peer, *, context, timeout):
        assert peer == PEERS[0] and context.check_hostname and timeout > 0
        return Wire(self)

    def answer(self, method, path, payload, name, password, *, ndjson):
        if name != "admin":
            user = {"username": name, "password": password}
            return self.users.request(method, path, payload, **user)
        if path.startswith(access.SECURITY_PATH):
            return self.users.request(method, path, payload)
        if path.endswith("/_stats/store"):
            assert path == f"/{self.index.index}/_stats/store"
            store = {"size_in_bytes": 100_000}
            return 200, {
                "_shards": {"failed": 0},
                "indices": {self.index.index: {"primaries": {"store": store}}},
            }
        if method == "DELETE":
            self.deleted += 1
            self.index.definition, self.index.documents = None, {}
            return 200, {"acknowledged": True}
        return self.index.request(method, path, payload, ndjson=ndjson)

    def changes(self):
        """Return the calls that change the index."""
        words = ("/_bulk", "/_refresh", "/_block/write")
        return [path for _, path in self.index.calls if path.endswith(words)]


class Wire:
    def __init__(self, server):
        self.server = server
        self.sock = self

    def request(self, method, path, *, body, headers):
        ndjson = headers["Content-Type"] == "application/x-ndjson"
        payload = body and (body.decode() if ndjson else json.loads(body))
        user = b64decode(headers["Authorization"].split()[1]).decode()
        status, value = self.server.answer(
            method, path, payload, *user.split(":"), ndjson=ndjson
        )
        self.response = Response(json.dumps(value).encode(), status=status)

    def getresponse(self):
        return self.response

    def settimeout(self, timeout):
        assert timeout > 0

    def abort(self):
        raise AssertionError("unexpected HTTP timeout")

    def finish(self):
        pass


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "private/index-ca").mkdir(parents=True, mode=0o700)
    for name in ("catalog", "build"):
        (tmp_path / name).mkdir(mode=0o700)
    tmp_path.chmod(0o700)
    (tmp_path / "private").chmod(0o700)
    admin = tmp_path / "private/index-admin"
    admin.write_text("a" * 64)
    admin.chmod(0o600)
    (tmp_path / "private/index-ca/root-ca.pem").write_text("fixture CA")
    return tmp_path


@pytest.fixture(autouse=True)
def names():
    with patch.object(visibility, "_get", return_value=["public"]) as get:
        yield get


@pytest.fixture
def snapshot(tmp_path_factory):
    """Let the download read these records instead of a CKAN site."""
    file = tmp_path_factory.mktemp("source") / "snapshot.jsonl"

    def use(rows):
        file.write_text("".join(json.dumps(row) + "\n" for row in rows))

    def offline(target, *, settings, **options):
        assert settings.force and settings.retry_source
        return sync.sync(target, snapshot=file, **options)

    use([_record(number, f"set-{number}") for number in range(1, 13)])
    with patch.object(catalog, "sync", side_effect=offline) as copy:
        copy.use = use
        yield copy


@pytest.fixture
def record(folder, snapshot):
    return catalog.download(folder, REVISION, MODEL_DIGEST)


@pytest.fixture
def server(folder, record):
    server = Server(_context(folder, record)["bundle"])
    with (
        patch.object(transport.ssl, "SSLContext"),
        patch.object(
            transport,
            "_PinnedHTTPSConnection",
            side_effect=lambda *args, **options: server.connect(
                *args, **options
            ),
        ),
        patch.object(
            UrllibTransport,
            "send",
            side_effect=lambda *args, **options: server.send(*args, **options),
        ),
    ):
        yield server


def _context(folder, record):
    service = catalog.build_inputs.service(
        record,
        active=None,
        state=folder,
        password="",
        ca="",
        embedding=IMAGES,
        peers=PEERS,
    )
    return catalog.build_inputs.service_context(service)


def build(folder, record, embedding=IMAGES, installed_bundle_id=None):
    """Build the catalog, and return its work folder and its last record."""
    catalog.build(folder, record, PEERS, embedding, installed_bundle_id)
    work = folder / "build" / record["bundle_id"]
    return work, json.loads((work / build_index.COMPLETION).read_text())


def password(work):
    return (work / access.SECRET_NAME).read_text().strip()


@contextmanager
def before_each_change(keep):
    """Call `keep` before a program changes a file name or a folder."""

    def step(real):
        def wrapped(*args, **options):
            keep()
            return real(*args, **options)

        return wrapped

    names = ("mkdir", "rename", "replace", "link", "unlink")
    with patch.multiple(os, **{name: step(vars(os)[name]) for name in names}):
        yield


def copied(folder, kept, states):
    """Copy the folder with its hard links, as an early end leaves it."""
    state = kept / str(len(states))
    subprocess.run(["cp", "-a", folder, state], check=True)
    return state


def restore(folder, state):
    # A finished catalog is read-only.
    subprocess.run(["chmod", "-R", "u+w", folder], check=True)
    for name in ("catalog", "build", catalog.RECORD):
        subprocess.run(["rm", "-rf", folder / name], check=True)
        if (state / name).exists():
            subprocess.run(["cp", "-a", state / name, folder], check=True)


@pytest.fixture
def kept(tmp_path_factory):
    return tmp_path_factory.mktemp("states")


def test_a_copy_of_the_metadata_goes_on_from_every_step(
    folder, snapshot, kept
):
    states = []
    with before_each_change(
        lambda: states.append(copied(folder, kept, states))
    ):
        record = catalog.download(folder, REVISION, MODEL_DIGEST)
    assert len(states) > 10
    for state in states:
        restore(folder, state)
        again = catalog.download(folder, REVISION, MODEL_DIGEST)
        assert again["bundle_id"] == record["bundle_id"]


def test_a_build_goes_on_from_every_step(folder, record, server, kept):
    states = []
    send = server.answer

    def keep():
        files = copied(folder, kept, states)
        index, users = vars(server.index), vars(server.users)
        states.append((files, copy.deepcopy((index, users))))

    def answer(*args, **options):
        keep()
        return send(*args, **options)

    server.answer = answer
    with before_each_change(keep):
        build(folder, record)
    server.answer = send
    assert len(states) > 40
    for files, (index, users) in states:
        restore(folder, files)
        vars(server.index).update(index)
        vars(server.users).update(users)
        work, done = build(folder, record)
        assert done["status"] == "vectors-complete" and not server.deleted
        assert server.users.password == password(work)
        assert len(server.index.documents) == 12


def test_a_repair_goes_on_from_every_step(folder, record, server, kept):
    """A run ended when the binding had two names, and the next one too."""
    work, _ = build(folder, record)
    os.link(work / access.BINDING_NAME, work / f".record-{'0' * 32}")
    states = []

    def keep():
        files = copied(folder, kept, states)
        states.append((files, copy.deepcopy(vars(server.users))))

    with before_each_change(keep):
        build(folder, record)
    assert len(states) > 5
    for files, users in states:
        restore(folder, files)
        vars(server.users).update(users)
        work, _ = build(folder, record)
        assert server.users.password == password(work)


def test_the_first_build_ends_with_a_read_only_user(folder, record, server):
    work, done = build(folder, record)
    assert done["status"] == "vectors-complete"
    assert tuple(
        done[key]
        for key in ("document_count", "computed_documents", "reused_documents")
    ) == (12, 12, 0)
    assert done["known_id_hit"] and done["write_block"]
    assert server.users.password == password(work)
    binding = json.loads((work / access.BINDING_NAME).read_text())
    assert binding["index"] == server.index.index
    service = json.loads((work / catalog.SERVICE).read_text())
    assert done["runtime_sha256"] == canonical_json_sha256(service)
    # A second invocation must accept the original receipt as it stands.
    assert build(folder, record)[1] == done


def test_a_second_build_changes_nothing(folder, record, server):
    build(folder, record)
    server.index.calls.clear()
    server.users.calls.clear()
    # A new image computes the same vectors, so a finished index stays.
    build(folder, record, OTHER_IMAGES)
    assert not server.changes() and not server.users.admin_writes()
    assert not server.deleted and len(server.inputs) == 2


def test_a_stopped_build_goes_on(folder, record, server):
    server.index.interrupted = True
    with pytest.raises(ValueError, match="transport_failed"):
        build(folder, record)
    written = len(server.index.documents)
    assert 0 < written < 12
    server.index.interrupted = False
    _, done = build(folder, record)
    assert done["written_this_invocation"] == 12 - written
    assert done["computed_documents"] == 12


def test_a_long_build_says_how_far_it_is(folder, record, server, capsys):
    real = build_index.build
    checkpoint = {"status": "checkpoint", "done_count": 7}
    with patch.object(
        build_index, "build", side_effect=[checkpoint, DEFAULT], wraps=real
    ) as run:
        build(folder, record)
    assert run.call_count == 2
    said = capsys.readouterr().out.splitlines()[-2:]
    assert said[0].startswith("Computing 12 vectors for 12 datasets.")
    assert said[1] == "7 datasets are done."


@pytest.mark.parametrize("status", [200, 404])
def test_vectors_of_two_images_never_share_an_index(
    folder, record, server, status
):
    server.index.interrupted = True
    with pytest.raises(ValueError, match="transport_failed"):
        build(folder, record)
    server.index.interrupted = False
    original = server.answer

    def deleted(method, *args, **options):
        result = original(method, *args, **options)
        return (status, {}) if method == "DELETE" else result

    with patch.object(server, "answer", deleted):
        _, done = build(folder, record, OTHER_IMAGES)
    assert server.deleted == 1
    assert done["written_this_invocation"] == 12


def test_a_refused_delete_keeps_the_old_build_for_the_retry(
    folder, record, server
):
    server.index.interrupted = True
    with pytest.raises(ValueError, match="transport_failed"):
        build(folder, record)
    server.index.interrupted = False
    service = folder / "build" / record["bundle_id"] / catalog.SERVICE
    before = service.read_bytes()
    old = server.answer

    def refused(method, *args, **options):
        if method == "DELETE":
            return 503, {}
        return old(method, *args, **options)

    with patch.object(server, "answer", refused):
        with pytest.raises(ValueError, match="catalog_index_deletion_failed"):
            build(folder, record, OTHER_IMAGES)
    assert service.read_bytes() == before
    _, done = build(folder, record, OTHER_IMAGES)
    assert server.deleted == 1
    assert done["written_this_invocation"] == 12


def test_a_lost_index_is_built_again(folder, record, server):
    build(folder, record)
    server.index.definition, server.index.documents = None, {}
    server.users.values.clear()
    server.users.password = None
    work, done = build(folder, record)
    assert done["written_this_invocation"] == 12
    assert server.users.password == password(work)


def test_an_index_of_unknown_origin_stays(folder, record, server):
    work, _ = build(folder, record)
    (work / catalog.SERVICE).unlink()
    server.index.calls.clear()
    with pytest.raises(ValueError, match="Nothing was changed"):
        build(folder, record)
    assert not server.changes() and not server.deleted


@pytest.mark.parametrize("image", [IMAGES, OTHER_IMAGES])
@pytest.mark.parametrize("damage", [None, ""])
def test_a_finished_index_stays_without_its_record(
    folder, record, server, image, damage
):
    work, _ = build(folder, record)
    (work / build_index.COMPLETION).unlink()
    if damage is not None:
        (work / build_index.COMPLETION).touch(mode=0o600)
    server.index.calls.clear()
    _, done = build(folder, record, image)
    assert not server.deleted and not server.changes()
    # The index itself was read again, down to its last vector.
    assert done["status"] == "vectors-complete"


def test_a_finished_index_is_looked_at_again(folder, record, server):
    build(folder, record)
    server.users.count = 11
    with pytest.raises(access.AccessError, match="search_incomplete"):
        build(folder, record)


@pytest.mark.parametrize(
    "lost",
    [
        [access.BINDING_NAME],
        [access.BINDING_NAME, access.SECRET_NAME],
        [build_index.COMPLETION],
        [catalog.SERVICE],
    ],
)
def test_the_index_of_the_running_site_never_changes(
    folder, record, server, lost
):
    work, _ = build(folder, record)
    for name in lost:
        (work / name).unlink()
    server.index.calls.clear()
    server.users.calls.clear()
    with pytest.raises(ValueError, match="Nothing was changed"):
        build(folder, record, OTHER_IMAGES, record["bundle_id"])
    assert not server.deleted and not server.changes()
    assert not server.users.admin_writes()


def test_the_lost_index_of_a_running_site_is_built_again(
    folder, record, server
):
    build(folder, record)
    server.index.definition, server.index.documents = None, {}
    server.users.values.clear()
    build(folder, record, installed_bundle_id=record["bundle_id"])
    assert len(server.index.documents) == 12


def test_a_user_of_unknown_origin_stays(folder, record, server):
    work, _ = build(folder, record)
    (work / access.BINDING_NAME).unlink()
    (work / access.SECRET_NAME).unlink()
    server.users.calls.clear()
    with pytest.raises(access.AccessError, match="recovery_required"):
        build(folder, record)
    assert not server.users.admin_writes()


@pytest.mark.parametrize("kind", access.KINDS)
def test_a_half_made_user_is_made_again(folder, record, server, kind):
    server.users.fail_put = kind
    with pytest.raises(access.AccessError, match="provision_failed"):
        build(folder, record)
    server.users.fail_put = None
    work, _ = build(folder, record)
    assert server.users.password == password(work)


def test_long_texts_go_to_the_model_in_small_requests(
    folder, snapshot, request
):
    row = _record(0, "long")
    row["notes"] = "雨" * 8000
    snapshot.use([row])
    record = request.getfixturevalue("record")
    server = request.getfixturevalue("server")
    with patch.object(os, "cpu_count", return_value=2):
        build(folder, record)
    assert [len(body["input"]) for body in server.inputs] == [8, 3]
    assert {body["options"]["num_thread"] for body in server.inputs} == {2}


def test_a_refresh_sends_small_requests_too(server):
    texts = ["title: example | text: chunk"] * 9
    service = {"active": True, "embedding_peer": PEERS[1]}
    context = {"service": service, "embedding": IMAGES}
    embed = writer.slot_embedding(context, float("inf"))
    assert len(list(embed(texts))) == 9
    assert server.inputs == [
        embedding.request_payload(group, truncate=True)
        for group in (texts[:8], texts[8:])
    ]


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"chunks": 13}, "catalog_index_baseline_mismatch"),
        ({"documents": 13}, "catalog_index_baseline_mismatch"),
        ({"known_id": "x"}, "catalog_projection_inventory_incomplete"),
        (None, "catalog_index_write_block_unverified"),
    ],
)
def test_only_a_whole_index_counts_as_finished(
    folder, record, server, change, code
):
    if change is None:
        server.index.persist_block = False
    with pytest.raises(ValueError, match=code):
        build(folder, record | (change or {}))
    assert not list(folder.rglob(build_index.COMPLETION))


def test_cached_catalog_refuses_another_embedding(folder, record, snapshot):
    with pytest.raises(
        ValueError, match="catalog_embedding_mismatch.*make-the-catalog-anew"
    ):
        catalog.download(folder, REVISION, embedding.R07_MODEL_DIGEST)
    assert catalog.read(folder, catalog.RECORD) == record
    assert snapshot.call_count == 1


def test_the_metadata_is_copied_once(folder, record, snapshot):
    assert record["documents"] == record["chunks"] == 12
    # The time of the copy isn't part of the revision.
    assert catalog.download(folder, "b" * 40, MODEL_DIGEST) == record
    assert snapshot.call_count == 1
    # The installed copy came from an older recipe.
    inputs.write(folder / catalog.RECORD, json.dumps({**record, "recipe": 3}))
    assert (
        catalog.download(folder, REVISION, MODEL_DIGEST)["recipe"]
        == catalog.RECIPE_VERSION
    )
    assert snapshot.call_count == 2


def test_without_a_refresh_an_older_version_makes_its_own_catalog(
    folder, record, monkeypatch
):
    newer = {**record, "recipe": catalog.RECIPE_VERSION + 1}
    inputs.write(folder / catalog.RECORD, json.dumps(newer))
    monkeypatch.setattr(policy, "NEWEST_RECIPE", policy.NEWEST_RECIPE - 1)
    run._check_source(folder, None, MODEL_DIGEST)
    made = catalog.download(folder, REVISION, MODEL_DIGEST)
    assert made["recipe"] == catalog.RECIPE_VERSION


def test_the_copy_counts_the_dates_that_the_search_cannot_read(
    folder, snapshot, capsys
):
    rows = [_record(number, f"set-{number}") for number in range(1, 13)]
    dates = [2015, "2015-3", "2015-03-01T08:00:00", "0001-01-01", ""]
    dates += ["2015/03/01", "1 March 2015", "2015-02-30", "2015-2017"]
    dates += ["２０２０", "<b>2019</b>", " 0001 "]
    for row, date in zip(rows, dates, strict=False):
        row["from"] = date
    site = replace(SITE, fields={"start_time": "from"})
    snapshot.use([site.translate(row) for row in rows])
    with patch.object(catalog, "SITE", site):
        catalog.download(folder, REVISION, MODEL_DIGEST)
    lines = capsys.readouterr().out.splitlines()
    assert "start_time: 5 of 12 datasets have a usable value." in lines
    assert (
        "WARNING: start_time: The search can't read 4 of 9 dates. "
        "It reads 2015, 2015-03 and 2015-03-01."
    ) in lines


def test_the_copy_distinguishes_missing_dates_from_unreadable_ones(
    folder, snapshot, capsys
):
    row = _record(1, "observations")
    row["start_time"] = "2015"
    snapshot.use([row])
    site = replace(SITE, fields={"start_time": "from", "end_time": "to"})
    with patch.object(catalog, "SITE", site):
        catalog.download(folder, REVISION, MODEL_DIGEST)
    out = capsys.readouterr().out
    assert "0 of 1 datasets have a usable value at `to`" in out
    assert "can't read" not in out
    with (
        patch.object(catalog, "SITE", site),
        patch.object(catalog, "date_bounds", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        catalog._show_fields([row], {})


def test_the_copy_says_how_often_a_field_has_a_value(folder, snapshot, capsys):
    rows = [_record(number, f"set-{number}") for number in range(1, 13)]
    for row in rows[:5]:
        row["subject"] = {"en": ["street lights"]}
    for row in rows:
        row["notes"] = "<p></p>"
    fields = {"keywords": "subject.en", "remarks": "subjects.en"}
    site = replace(SITE, fields=fields)
    snapshot.use([site.translate(row) for row in rows])
    with patch.object(catalog, "SITE", site):
        catalog.download(folder, REVISION, MODEL_DIGEST)
    _, *lines = capsys.readouterr().out.splitlines()
    assert lines == [
        "WARNING: 0 of 12 datasets have a usable value at `notes`. "
        "Is this path right?",
        "keywords: 5 of 12 datasets have a usable value.",
        "WARNING: 0 of 12 datasets have a usable value at `subjects.en`. "
        "Is this path right?",
        "keywords: 0 of 12 lost a value.",
        "remarks: 0 of 12 lost a value.",
    ]


@pytest.mark.parametrize(
    ("error", "says"),
    [
        (
            MetadataSourceError(
                "refused", code="source_http_status", http_status=403
            ),
            "source_http_status 403. The source returned an unexpected",
        ),
        (
            ssl.SSLCertVerificationError(1, "self-signed"),
            "source_tls_certificate. Source TLS certificate verification",
        ),
        (
            MetadataSourceError("too many", code="source_record_invalid"),
            "source_record_invalid. Check for a missing ID",
        ),
        (
            MetadataSourceError("too many", code="source_catalog_too_large"),
            "source_catalog_too_large. Set site.filter",
        ),
    ],
)
def test_a_failed_copy_names_its_reason_and_its_file(folder, error, says):
    with (
        patch.object(ckan, "fetch_page", side_effect=error),
        pytest.raises(ValueError, match="couldn't be copied") as stopped,
    ):
        catalog.download(folder, REVISION, MODEL_DIGEST)
    message = str(stopped.value)
    assert f"couldn't be copied: {says}" in message
    file = Path(message.rpartition("The details are in ")[2])
    assert json.loads(file.read_text())["failure_code"] == says.split()[
        0
    ].rstrip(".")
    assert folder in file.parents and not (folder / catalog.RECORD).exists()


@pytest.fixture
def copy_site(folder, monkeypatch):
    def copy_rows(rows, fields):
        site = replace(SITE, fields=fields, filter="organization:parks")
        monkeypatch.setattr(ckan, "SITE", site)
        monkeypatch.setattr(catalog, "SITE", site)
        monkeypatch.setattr(scan_pair, "SITE", site)
        monkeypatch.setattr(scan_pair.Pace, "wait_from_now", lambda self: None)
        monkeypatch.setattr(
            ckan,
            "fetch_page",
            lambda after, size, deadline: keyset_page(rows, after, size),
        )
        return catalog.download(folder, REVISION, MODEL_DIGEST)

    return copy_rows


def test_only_a_majority_of_lost_titles_stops_install(
    copy_site, folder, capsys
):
    rows = [
        dataset(1, title="河川", title_translated={"zh": "河川"}),
        dataset(2, title="水質", title_translated={"en": "Water quality"}),
        dataset(3, title="Birds", title_translated={"en": "Birds"}),
    ]
    fields = {"title": "title_translated.en", "notes": "missing"}
    for row in rows:
        row["notes"] = "資料說明"
    rows[0]["notes"] = " "
    rows[1]["notes"] = "Details"
    rows[2]["title_translated"] = {"en": " "}
    with pytest.raises(ValueError, match="site.fields.title"):
        copy_site(rows, fields)
    assert not (folder / catalog.RECORD).exists()
    out = capsys.readouterr().out
    assert "title: 2 of 3" in out and "/dataset/" + rows[0]["id"] in out
    assert "notes: 2 of 3" in out and "/dataset/" + rows[1]["id"] in out
    assert "資料說明" not in out
    fields["title"] = ["title_translated.en", "title"]
    assert copy_site(rows, fields)["documents"] == 3
    assert "title: 0 of 3" in capsys.readouterr().out


def test_half_or_already_missing_is_not_a_majority(copy_site, capsys):
    rows = [dataset(1, title="河川"), dataset(2, title="")]
    assert copy_site(rows, {"title": "title_translated.en"})["documents"] == 2
    out = capsys.readouterr().out
    assert "WARNING" in out and "title: 1 of 2" in out
    assert rows[0]["id"] in out and rows[1]["id"] not in out


@pytest.mark.parametrize("count", [100_000, 100_001])
def test_whole_site_limit_before_filtered_copy(
    copy_site, names, capsys, count
):
    names.return_value = ["public"] * count
    rows = [dataset(1, notes="Description")]
    assert copy_site(rows, {})["documents"] == 1
    out = capsys.readouterr().out
    assert names.call_count == 1
    assert names.call_args.args[:2] == ("package_list", {})
    if count > 100_000:
        assert "100,001" in out and "100,000" in out
        assert out.index("100,001") < out.index("Copying")
    else:
        assert "WARNING" not in out
    copy_site(rows, {})
    assert names.call_count == 1


def test_an_unavailable_list_warns_without_printing_the_error(
    copy_site, names, capsys
):
    names.side_effect = OSError("untrusted text")
    assert copy_site([dataset()], {})["documents"] == 1
    out = capsys.readouterr().out
    assert "WARNING" in out and "package_list" in out
    assert "untrusted text" not in out


def test_a_new_name_reuses_the_first_copy(folder, record, snapshot):
    renamed = replace(SITE, name={"zh": "公開資料", "en": "Public Data"})
    site = json.dumps(renamed.settings())
    with patch.dict(os.environ, DEPOSITAR_SITE=site):
        assert catalog.download(folder, REVISION, MODEL_DIGEST) == record
    assert len(list((folder / "catalog").iterdir())) == 1


def test_the_hourly_check_must_have_a_known_catalog_source(folder, record):
    previous = folder / nightly.SETTINGS
    for settings in (None, {"environment": {}}):
        if settings:
            inputs.write(previous, json.dumps(settings))
        with pytest.raises(ValueError, match="refresh-settings.json"):
            run._check_source(folder, 0, MODEL_DIGEST)
    with pytest.raises(ValueError, match="refresh-settings.json"):
        run._check_source(folder, None, MODEL_DIGEST)


def test_another_site_gets_a_cache_of_its_own(folder, record, snapshot):
    snapshot.use([_record(1, "other")])
    changed = replace(SITE, filter="organization:parks")
    with patch.dict(os.environ, DEPOSITAR_SITE=json.dumps(changed.settings())):
        other = catalog.download(folder, REVISION, MODEL_DIGEST)
    assert other["documents"] == 1
    assert len(list((folder / "catalog").iterdir())) == 2


def test_the_nightly_refresh_can_go_on_from_here(folder, record, server):
    """The first night starts with what the installation wrote down."""
    build(folder, record)
    record = {**record, "slot": "first"}
    inputs.write(folder / "private/api_key", "a" * 64)
    done = subprocess.CompletedProcess([], 0)
    with (
        patch.dict(os.environ, KUBECONFIG="fixture", clear=True),
        patch.object(
            nightly,
            "get",
            return_value=json.dumps(
                {
                    "metadata": {"uid": "api-service"},
                    "spec": {
                        "selector": {"depositarai-catalog-slot": "first"}
                    },
                }
            ).encode(),
        ),
        patch.object(nightly.subprocess, "run", return_value=done),
        patch.object(nightly.units, "switch_timers"),
        patch.object(
            nightly.build_records,
            "write_record",
            wraps=nightly.build_records.write_record,
        ) as write,
    ):
        nightly.configure(
            folder, "library", record, IMAGES, {"files": {"per_night": 0}}
        )
    assert catalog.RECORD not in [
        call.args[1] for call in write.call_args_list
    ]
    cfg = json.loads((folder / nightly.SETTINGS).read_text())
    assert cfg["environment"] == {
        "SITE_NAMESPACE": "library",
        "DEPOSITAR_SITE": "",
    }
    seed = cfg["seed"]
    assert seed["slot"] == "first"
    assert refresh_once(cfg, seed)["status"] == "unchanged"
    bundle = _context(folder, record)["bundle"]
    donor, _ = reuse.routed_lookup(
        server.index,
        bundle,
        seed,
        chunks.embedding_identity(cfg["embedding"]),
    )
    for row in bundle.documents:
        assert donor(row["dataset_id"], chunks.split(row["content"]))


def refresh_once(cfg, seed):
    """Run a refresh on a cluster that serves the seed, without new data."""
    slot = journal.api_name(seed["slot"])
    reranker = {"name": "SEARCH_API_RERANK_ENABLED", "value": "1"}
    pod = {"containers": [{"name": "api", "env": [reranker]}]}
    deployment = {
        "metadata": {"name": slot},
        "spec": {"template": {"spec": pod}},
    }
    model = cfg["embedding"]["services"]["ollama-embedding"]
    vectors = {"spec": {"template": {"spec": {"containers": [model]}}}}
    amounts = {"cpu": "2", "memory": "2Gi"}
    node = {"metadata": {"name": "n"}, "status": {"allocatable": amounts}}
    selector = {journal.SLOT: seed["slot"]}
    resources = {
        ("service", journal.API): {
            "metadata": {"uid": "api-service"},
            "spec": {"selector": selector, "clusterIP": "192.0.2.2"},
        },
        ("deployment", slot): deployment,
        ("deployment", "filtered-embedding"): vectors,
        ("deployments",): {"items": [deployment]},
        ("nodes",): {"items": [node]},
        ("pods", "--all-namespaces"): {"items": []},
    }
    target = ("fixture-api", "192.0.2.3")
    version = {
        "revision": seed["revision"],
        "catalog_manifest_sha256": seed["manifest"],
    }

    def ready(request, **_options):
        url = urlsplit(request.url)
        assert (url.hostname, url.path) == ("192.0.2.2", "/readyz")
        answer = {"ready": True, "documents": seed["documents"]}
        body = json.dumps({**answer, "reranker_ready": True}).encode()
        return HTTPResponse(200, (), body, request.url)

    same = {"status": "no_search_change"}
    same |= {"added": [], "missing": [], "changed": []}
    tls = {"status": "ready", "code": "ok", "findings": []}
    with (
        patch.object(refresh, "datetime") as clock,
        patch.object(prepare, "datetime", clock),
        patch.object(
            cluster.Cluster,
            "get",
            side_effect=lambda *what, **_options: resources[what],
        ),
        patch.object(cluster.Cluster, "target", return_value=target),
        patch.object(cluster.Cluster, "endpoints", return_value=[target]),
        patch.object(
            preflight,
            "check_refresh_tls",
            return_value=(
                preflight.admin(
                    cluster.Cluster(cfg, refresh.time.monotonic() + 120),
                    cfg,
                    PEERS[0],
                ),
                tls,
            ),
        ),
        patch.object(cluster, "read_routed_version", return_value=version),
        patch.object(UrllibTransport, "send", side_effect=ready),
        patch.object(
            source_identity,
            "require_clean_revision",
            return_value=seed["revision"],
        ),
        patch.object(
            sync,
            "sync",
            return_value={
                "diff": same,
                "fetched_at": 1797535800,
                "source_count_checks": [{}],
                "resource_profiles": {},
            },
        ) as copy,
    ):
        clock.now.return_value = datetime(
            2026, 12, 17, 19, 30, tzinfo=timezone.utc
        )
        report = refresh.run(cfg)
    baseline = copy.call_args.kwargs["baseline"]
    assert isinstance(baseline, storage.Baseline)
    assert baseline.path == Path(seed["bundle_path"])
    assert baseline.manifest_sha256 == seed["manifest"]
    return report
